"""Pluggable platform & ecosystem adapters for multi-platform discovery inside Automatic libraries.

Each adapter detects either:
1. A platform library subtree container (e.g., an `Unreal/` directory tree) and delegates the
   entire subtree to its first-class discovery engine, OR
2. A corroborated multi-file platform bundle/project directory (Unity, Godot, Blender/3D pack,
   After Effects/Premiere template, Webfont kit, macOS package bundle, PBR Material pack) and
   collapses it into a single clean catalog asset with platform metadata and previews.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from app.services.descriptors import clean_asset_title, slugify
from app.services.discovery import (
    ARCHIVE_EXTENSIONS,
    DEFAULT_DISCOVERY_CONFIG,
    DESCRIPTOR_EXTENSIONS,
    IMAGE_EXTENSIONS,
    SHORTCUT_EXTENSIONS,
    DiscoveredAsset,
    DiscoveredPreview,
    DiscoveredVersion,
    _collect_local_previews,
    _compute_fingerprint,
    _fast_scandir_size,
    discover_unreal,
)
from app.services.handler_contracts import DiscoveryRequest, DiscoveryResult
from app.services.media_inspectors import detect_texture_map_role

# Top-level Unreal library root names that indicate an embedded Unreal Engine asset repository.
UNREAL_LIBRARY_ROOT_NAMES = frozenset({
    "unreal",
    "unreal engine",
    "unreal_engine",
    "unrealengine",
    "unreal assets",
    "unreal_assets",
    "ue",
    "ue4",
    "ue5",
    "ue assets",
    "ue4 assets",
    "ue5 assets",
    "fab",
    "fab assets",
})

# Classic Unreal category folder names (from DEFAULT_DISCOVERY_CONFIG known_container_dirs).
UNREAL_CATEGORY_CONTAINER_NAMES = frozenset(DEFAULT_DISCOVERY_CONFIG["known_container_dirs"])

# Directory names that are ALWAYS generic category containers and must never be collapsed as a single pack.
NEVER_COLLAPSE_CONTAINER_NAMES = (
    UNREAL_LIBRARY_ROOT_NAMES
    | UNREAL_CATEGORY_CONTAINER_NAMES
    | frozenset({
        "video", "videos", "elements", "fonts", "paterns", "patterns",
        "power point templates", "powerpoint", "powerpoint templates", "presentations",
        "resumes", "sounds", "web design", "brushes", "keynote",
        "after effects templates", "after effects", "premiere", "stock photos",
        "logos", "lr presets", "presets", "actions", "style layers", "luts",
        "models", "3d", "3d models", "blender", "unity", "godot", "graphics",
        "icons", "vectors", "mockups", "documents", "docs", "photos", "photography",
        "images", "templates", "overlays", "transitions", "music", "sfx",
    })
)

_MACOS_PACKAGE_BUNDLES: dict[str, tuple[str, str, str, tuple[str, ...]]] = {
    ".key": ("key", "document", "documents-templates", ("apple-iwork",)),
    ".pages": ("pages", "document", "documents-templates", ("apple-iwork",)),
    ".numbers": ("numbers", "document", "documents-templates", ("apple-iwork",)),
    ".fcpbundle": ("fcpbundle", "video_project", "motion-video", ("final-cut-pro",)),
    ".logicx": ("logicx", "audio", "audio", ("logic-pro",)),
    ".garageband": ("garageband", "audio", "audio", ("garageband",)),
}

def is_native_package_folder(name: str) -> bool:
    return os.path.splitext(name)[1].casefold() in _MACOS_PACKAGE_BUNDLES


_MOTION_PROJECT_EXTS: dict[str, tuple[str, str, tuple[str, ...]]] = {
    ".aep": ("aep", "motion_project", ("adobe-after-effects",)),
    ".aet": ("aet", "motion_project", ("adobe-after-effects",)),
    ".aepx": ("aepx", "motion_project", ("adobe-after-effects",)),
    ".prproj": ("prproj", "video_project", ("adobe-premiere-pro",)),
    ".drp": ("drp", "video_project", ("davinci-resolve",)),
}

_MOTION_FOOTAGE_DIRS = frozenset({
    "(files)",
    "(footage)",
    "footage",
    "media",
    "(sourceimages)",
    "sourceimages",
    "pre-rendered elements",
    "pre-rendered",
    "precomps",
    "proxy",
})

_DCC_3D_SCENE_EXTS: dict[str, tuple[str, tuple[str, ...]]] = {
    ".blend": ("blend", ("blender",)),
    ".c4d": ("c4d", ("cinema4d",)),
    ".ma": ("ma", ("maya",)),
    ".mb": ("mb", ("maya",)),
    ".max": ("max", ("3dsmax",)),
    ".hip": ("hip", ("houdini",)),
    ".hipnc": ("hip", ("houdini",)),
    ".fbx": ("fbx", ("blender", "maya")),
    ".glb": ("glb", ("blender", "maya")),
    ".gltf": ("gltf", ("blender", "maya")),
    ".obj": ("obj", ("blender", "maya")),
}

_DCC_TEXTURE_SUBDIRS = frozenset({"textures", "texture", "maps", "tex", "materials"})
_WEBFONT_EXTS = frozenset({".woff", ".woff2", ".eot"})
_FONT_ALL_EXTS = frozenset({".ttf", ".otf", ".ttc", ".woff", ".woff2", ".eot"})
_WEBFONT_SUPPORT_EXTS = frozenset({".css", ".html", ".htm", ".svg", ".txt", ".md", ".json", ".js"})
_PBR_IMAGE_EXTS = frozenset({".png", ".jpg", ".jpeg", ".webp", ".tif", ".tiff", ".tga", ".exr", ".hdr", ".dds", ".bmp"})

_UNITY_VERSION_RE = re.compile(r"m_EditorVersion:\s*([0-9]+\.[0-9]+[^\s]*)", re.IGNORECASE)
_GODOT_NAME_RE = re.compile(r'^\s*config/name\s*=\s*"([^"]{1,160})"', re.MULTILINE)
_GODOT_FEATURES_RE = re.compile(r'config/features\s*=\s*PackedStringArray\(([^)]+)\)')
_LOCAL_DOC_MAX_BYTES = 64 * 1024
_PBR_SUFFIX_RE = re.compile(
    r"(?:[ _.-]+(?:1k|2k|4k|8k|16k|lod\d+))?"
    r"[ _.-]+(?:base[_ -]?color|basecolor|albedo|diffuse|diff|col|color|normal(?:[_ -]?(?:gl|dx))?|nrm|nor|"
    r"roughness|rough|rgh|metallic|metalness|metal|met|ambient[_ -]?occlusion|ao|occ|occlusion|"
    r"height|disp|displacement|bump|emissive|emission|opacity|alpha|mask|specular|spec|gloss|glossiness|"
    r"orm|arm|rma|mra|preview|thumb(?:nail)?)$",
    re.IGNORECASE,
)


def _read_bounded_text(path: Path, max_bytes: int = 16384) -> str | None:
    """Safely read up to `max_bytes` from a regular file after checking bounds."""
    try:
        info = path.lstat()
        if info.st_size <= 0 or info.st_size > 16 * 1024 * 1024:
            return None
        with path.open("rb") as handle:
            raw = handle.read(max_bytes)
        return raw.decode("utf-8", errors="replace")
    except OSError:
        return None


def _pbr_base_stem(filename: str) -> str:
    stem = os.path.splitext(filename)[0]
    cleaned = _PBR_SUFFIX_RE.sub("", stem)
    # Strip trailing resolution token if another remained (e.g. OakFloor_4K -> OakFloor)
    cleaned = re.sub(r"[ _.-]+(?:1k|2k|4k|8k|16k)$", "", cleaned, flags=re.IGNORECASE)
    return cleaned.strip(" _.-").casefold()


def _collect_local_product_evidence(
    directory: Path,
    root: Path,
    files: list[os.DirEntry],
) -> tuple[list[Any], dict[str, Any], str | None, str | None]:
    """Read local shortcuts (.url/.webloc) and bounded docs/manifests without any network requests."""
    import json
    from app.services.shortcuts import parse_shortcut_file
    from app.services.source_evidence import document_references, manifest_source_fields

    links: list[Any] = []
    evidence: dict[str, Any] = {}
    description_hint: str | None = None
    publisher_hint: str | None = None
    source_candidates: list[dict] = []

    for entry in files:
        ext = os.path.splitext(entry.name)[1].casefold()
        name_low = entry.name.casefold()
        path = Path(entry.path)
        if ext in SHORTCUT_EXTENSIONS:
            try:
                rel_file = path.relative_to(root).as_posix()
                parsed = parse_shortcut_file(path)
                if parsed is not None:
                    parsed.source_file = rel_file
                    links.append(parsed)
            except (OSError, ValueError):
                continue
        elif name_low in ("package.json", "manifest.json", "product.json"):
            text = _read_bounded_text(path, max_bytes=_LOCAL_DOC_MAX_BYTES)
            if not text:
                continue
            try:
                data = json.loads(text)
            except (ValueError, RecursionError):
                continue
            if isinstance(data, dict):
                source_candidates.extend(manifest_source_fields(data, name_low))
                if isinstance(data.get("product_id") or data.get("id"), str):
                    evidence["local_product_id"] = str(data.get("product_id") or data.get("id"))[:120]
                if isinstance(data.get("publisher") or data.get("author"), str):
                    val = str(data.get("publisher") or data.get("author")).strip()[:160]
                    if val:
                        publisher_hint = val
                        evidence["publisher"] = val
                elif isinstance(data.get("author"), dict) and isinstance(data["author"].get("name"), str):
                    val = data["author"]["name"].strip()[:160]
                    if val:
                        publisher_hint = val
                        evidence["publisher"] = val
                if isinstance(data.get("description"), str) and data["description"].strip():
                    description_hint = data["description"].strip()[:1000]
                    evidence["description"] = description_hint
                if isinstance(data.get("license"), str) and data["license"].strip():
                    evidence["license"] = data["license"].strip()[:200]
                if isinstance(data.get("version"), str) and data["version"].strip():
                    evidence["version"] = data["version"].strip()[:64]
                evidence["manifest_file"] = entry.name
        elif name_low in ("readme.md", "readme.txt"):
            text = _read_bounded_text(path, max_bytes=8192)
            if text:
                source_candidates.extend(document_references(text))
                lines = [ln.strip().lstrip("#").strip() for ln in text.splitlines() if ln.strip()]
                snippet = " ".join(lines[:4])[:600]
                if snippet:
                    evidence["readme_excerpt"] = snippet
                    if not description_hint:
                        description_hint = snippet
        elif name_low in ("license.txt", "license.md", "license"):
            text = _read_bounded_text(path, max_bytes=4096)
            if text:
                source_candidates.extend(document_references(text))
                first_line = next((ln.strip() for ln in text.splitlines() if ln.strip()), "")
                if first_line:
                    evidence["license_excerpt"] = first_line[:240]

    if source_candidates:
        evidence["source_candidates"] = sorted(source_candidates, key=lambda row: (
            row["evidence"] != "structured_manifest", row["provider"], row["product_id"], row.get("edition", ""),
        ))[:15]
    return links, evidence, description_hint, publisher_hint


@dataclass(frozen=True, slots=True)
class SubtreeDelegation:
    platform: str
    reason: str


def is_unreal_library_container(
    directory: Path,
    relative: str,
    dirs: list[os.DirEntry],
    files: list[os.DirEntry],
) -> SubtreeDelegation | None:
    """Detect an embedded Unreal Engine asset repository/category tree to delegate to discover_unreal()."""
    if not dirs:
        return None
    name_low = directory.name.casefold().strip()
    dir_names_lower = {d.name.casefold() for d in dirs}
    file_exts_lower = {os.path.splitext(f.name)[1].casefold() for f in files}

    # If the folder itself is a single Unreal project/plugin/VaultCache, let pack rules handle it directly.
    if file_exts_lower & DESCRIPTOR_EXTENSIONS:
        return None
    if "content" in dir_names_lower and ("config" in dir_names_lower or "plugins" in dir_names_lower):
        return None
    if "data" in dir_names_lower and any(f.name.casefold() == "manifest" for f in files):
        return None

    # 1. Explicit Unreal library root name (e.g. `Unreal/`, `Unreal Engine/`, `UE5/`, `Fab/`)
    if name_low in UNREAL_LIBRARY_ROOT_NAMES:
        # Corroborate with at least one subfolder (avoids empty folders)
        if dirs:
            return SubtreeDelegation(platform="unreal", reason="unreal_library_root")

    # 2. Structural Unreal category container (>= 3 Unreal category dirs whose children look like packs, not loose .uasset)
    cat_hits = dir_names_lower & UNREAL_CATEGORY_CONTAINER_NAMES
    if len(cat_hits) >= 3 and "content" not in dir_names_lower:
        # Verify at least one category folder contains nested pack folders, archives, or marketplace shortcuts
        checked = 0
        has_pack_structure = False
        for d in dirs:
            if d.name.casefold() not in cat_hits:
                continue
            checked += 1
            if checked > 4:
                break
            try:
                with os.scandir(d.path) as it:
                    for idx, child in enumerate(it):
                        if idx >= 16:
                            break
                        cext = os.path.splitext(child.name)[1].casefold()
                        if cext in (ARCHIVE_EXTENSIONS | SHORTCUT_EXTENSIONS | DESCRIPTOR_EXTENSIONS):
                            has_pack_structure = True
                            break
                        if child.is_dir(follow_symlinks=False):
                            # Check for version hints like "4.27", "5.3", "5.4" in subfolder name
                            if re.search(r"\b(?:4\.\d{1,2}|5\.\d)\b", child.name):
                                has_pack_structure = True
                                break
            except OSError:
                continue
            if has_pack_structure:
                break
        if has_pack_structure:
            return SubtreeDelegation(platform="unreal", reason="unreal_category_tree")
    return None


def delegate_unreal_subtree(
    root: Path,
    relative: str,
    request: DiscoveryRequest,
    config: dict[str, Any],
    *,
    max_items: int | None = None,
    target: str | None = None,
) -> DiscoveryResult:
    """Delegate an embedded Unreal library subtree to Depot's first-class Unreal discovery engine.

    Runs `discover_unreal` rooted at `root / relative` so top-level Unreal category folders
    (`Animations`, `Blueprints`, `Enviroments`, `Vigilante`, `POLYGON`, `Plug-ins`, ...)
    behave identically to a dedicated Unreal Engine library, then rebases all relative paths
    back onto the parent library root.
    """
    prefix = relative.strip("/")
    sub_root = root / prefix
    sub_target: str | None = None
    if target is not None:
        if not prefix:
            sub_target = target
        elif target == prefix:
            sub_target = None
        elif target.startswith(prefix + "/"):
            sub_target = target[len(prefix) + 1 :]
        else:
            from app.services.handler_contracts import ScanCoverage, ScanStatus

            return DiscoveryResult((), ScanCoverage(ScanStatus.COMPLETE, prefix), ())

    def _rebase(rel: str) -> str:
        clean = rel.strip("/")
        return "/".join(part for part in (prefix, clean) if part)

    def _rebased_progress(details: dict[str, Any]) -> None:
        if request.on_progress is None:
            return
        patched = dict(details)
        if patched.get("current_path"):
            patched["current_path"] = _rebase(str(patched["current_path"]))
        if patched.get("recent_items"):
            patched["recent_items"] = [_rebase(str(p))[:140] for p in patched["recent_items"]]
        request.on_progress(patched)

    sub_request = DiscoveryRequest(
        subtree="",
        cursor=None,
        limits=request.limits,
        cancelled=request.cancelled,
        on_progress=_rebased_progress if request.on_progress else None,
    )
    res = discover_unreal(
        sub_root,
        sub_request,
        config_override=config,
        max_items=max_items,
        target=sub_target,
    )
    tagged: list[DiscoveredAsset] = []
    for asset in res.assets:
        meta = dict(asset.technical_metadata or {})
        meta.setdefault("platform", {"ecosystem": "unreal", "delegated_root": prefix})
        rebased_versions = [
            replace(
                v,
                relative_path=_rebase(v.relative_path),
                part_paths=[_rebase(p) for p in v.part_paths],
            )
            for v in asset.versions
        ]
        rebased_previews = [
            replace(p, relative_path=_rebase(p.relative_path))
            for p in asset.previews
        ]
        rebased_links = [
            replace(lnk, source_file=_rebase(lnk.source_file) if lnk.source_file else None)
            for lnk in asset.links
        ]
        tagged.append(
            replace(
                asset,
                relative_path=_rebase(asset.relative_path),
                versions=rebased_versions,
                previews=rebased_previews,
                links=rebased_links,
                handler_id="unreal",
                applications=("unreal",),
                technical_metadata=meta,
            )
        )
    rebased_coverage = replace(
        res.coverage,
        subtree=prefix,
        gaps=tuple(replace(g, relative_path=_rebase(g.relative_path)) for g in res.coverage.gaps),
        exclusions=tuple(replace(e, relative_path=_rebase(e.relative_path)) for e in res.coverage.exclusions),
    )
    return DiscoveryResult(tuple(tagged), rebased_coverage, res.warnings)


def _build_platform_bundle(
    root: Path,
    directory: Path,
    relative: str,
    *,
    pkg_format: str,
    kind: str,
    category_slug: str,
    applications: tuple[str, ...],
    reason: str,
    config: dict[str, Any],
    title_override: str | None = None,
    platform_meta: dict[str, Any] | None = None,
    extra_meta: dict[str, Any] | None = None,
    previews_override: list[DiscoveredPreview] | None = None,
    version_label: str | None = None,
    files: list[os.DirEntry] | None = None,
) -> DiscoveredAsset:
    """Create a normalized single-card bundle asset for any supported creative platform."""
    rel_parts = relative.split("/")
    subcat = rel_parts[0] if len(rel_parts) >= 2 else None
    title = title_override or clean_asset_title(directory.name) or directory.name
    st = directory.stat(follow_symlinks=False)
    total_size = 0
    file_count = 0
    size_truncated = False
    if config.get("compute_dir_sizes", True):
        total_size, file_count, size_truncated = _fast_scandir_size(
            directory,
            timeout_sec=float(config.get("dir_size_timeout_sec", 2.5)),
            traversal=config.get("_traversal"),
        )
    previews = (
        previews_override
        if previews_override is not None
        else _collect_local_previews(directory, root, max_depth=2, cfg=config)
    )
    local_links, local_evidence, desc_hint, pub_hint = (
        _collect_local_product_evidence(directory, root, files) if files else ([], {}, None, None)
    )
    fingerprint = _compute_fingerprint(relative, st.st_mtime, total_size, f"{reason}:2:{pkg_format}:{file_count}")
    tech_meta: dict[str, Any] = {
        "discovery_reason": reason,
        "size_truncated": size_truncated,
        "creative": {
            "kind": kind,
            "format": pkg_format,
            "applications": applications,
            "confidence": "high",
            "extension": pkg_format,
            "revision": "2",
        },
    }
    if platform_meta:
        tech_meta["platform"] = platform_meta
    if extra_meta:
        tech_meta.update(extra_meta)
    if local_evidence:
        tech_meta["local_product_evidence"] = local_evidence
    return DiscoveredAsset(
        relative_path=relative,
        title=title,
        original_name=directory.name,
        slug=slugify(title),
        description=desc_hint or "",
        publisher=pub_hint,
        category_slug=category_slug,
        subcategory=subcat,
        package_format=pkg_format,
        total_size_bytes=total_size,
        file_count=max(1, file_count),
        source_mtime=st.st_mtime,
        content_fingerprint=fingerprint,
        technical_metadata=tech_meta,
        versions=[
            DiscoveredVersion(
                version_label or f"{pkg_format.upper()} Package",
                None,
                "extracted_folder",
                relative,
                [relative],
                total_size,
                st.st_mtime,
                True,
            )
        ],
        previews=previews,
        links=local_links,
        kind=kind,
        handler_id="automatic",
        applications=applications,
    )


def match_platform_bundle(
    root: Path,
    directory: Path,
    relative: str,
    dirs: list[os.DirEntry],
    files: list[os.DirEntry],
    config: dict[str, Any],
) -> DiscoveredAsset | None:
    """Check registered non-Unreal platform bundle adapters in priority order."""
    if not relative:
        return None
    name_low = directory.name.casefold().strip()
    dir_names_lower = {d.name.casefold() for d in dirs}
    file_names_lower = {f.name.casefold() for f in files}

    # 1. Apple iWork / macOS package bundles (.key, .pages, .numbers, .fcpbundle, .logicx, .garageband)
    dir_suffix = os.path.splitext(directory.name)[1].casefold()
    if dir_suffix in _MACOS_PACKAGE_BUNDLES and (dirs or files):
        pkg_fmt, pkg_kind, pkg_cat, pkg_apps = _MACOS_PACKAGE_BUNDLES[dir_suffix]
        return _build_platform_bundle(
            root, directory, relative,
            pkg_format=pkg_fmt, kind=pkg_kind, category_slug=pkg_cat,
            applications=pkg_apps, reason="macos_package_bundle", config=config,
            platform_meta={"ecosystem": "apple", "bundle_format": pkg_fmt},
        )

    # Never collapse top-level/generic category folders into a single bundle
    if name_low in NEVER_COLLAPSE_CONTAINER_NAMES:
        return None

    # 2. Unity Engine Project (Assets/ + ProjectSettings/ corroborated by ProjectVersion.txt or .unity)
    if "assets" in dir_names_lower and "projectsettings" in dir_names_lower:
        ps_dir = next(d for d in dirs if d.name.casefold() == "projectsettings")
        pv_file = Path(ps_dir.path) / "ProjectVersion.txt"
        unity_version: str | None = None
        if pv_file.is_file():
            head = _read_bounded_text(pv_file, max_bytes=4096)
            if head:
                m = _UNITY_VERSION_RE.search(head)
                if m:
                    unity_version = m.group(1)
        if unity_version is not None or (Path(ps_dir.path) / "ProjectSettings.asset").is_file():
            return _build_platform_bundle(
                root, directory, relative,
                pkg_format="unity", kind="unity_project", category_slug="complete-projects",
                applications=("unity",), reason="unity_project", config=config,
                platform_meta={"ecosystem": "unity", "engine_version": unity_version},
                version_label=f"Unity {unity_version}" if unity_version else "Unity Project",
                files=files,
            )

    # 3. Godot Engine Project (project.godot)
    if "project.godot" in file_names_lower:
        pg_entry = next(f for f in files if f.name.casefold() == "project.godot")
        godot_name: str | None = None
        godot_ver: str | None = None
        text = _read_bounded_text(Path(pg_entry.path), max_bytes=16384)
        if text:
            nm = _GODOT_NAME_RE.search(text)
            if nm:
                godot_name = nm.group(1).strip()
            fm = _GODOT_FEATURES_RE.search(text)
            if fm:
                ver_m = re.search(r'"(\d+\.\d+)"', fm.group(1))
                if ver_m:
                    godot_ver = ver_m.group(1)
        return _build_platform_bundle(
            root, directory, relative,
            pkg_format="godot", kind="godot_project", category_slug="complete-projects",
            applications=("godot",), reason="godot_project", config=config,
            title_override=godot_name or None,
            platform_meta={"ecosystem": "godot", "engine_version": godot_ver},
            version_label=f"Godot {godot_ver}" if godot_ver else "Godot Project",
            files=files,
        )

    # 4. Adobe Motion / Video Template Pack (.aep/.aet/.aepx/.prproj/.drp + (Footage)/ or Footage/ or Media/)
    motion_lead = next(
        (
            _MOTION_PROJECT_EXTS[os.path.splitext(f.name)[1].casefold()]
            for f in files
            if os.path.splitext(f.name)[1].casefold() in _MOTION_PROJECT_EXTS
        ),
        None,
    )
    if motion_lead is not None and (dir_names_lower & _MOTION_FOOTAGE_DIRS):
        pkg_fmt, pkg_kind, pkg_apps = motion_lead
        previews = _collect_local_previews(directory, root, max_depth=2, cfg=config)
        named_gifs = [
            entry for entry in files if entry.name.casefold().endswith(".gif")
            and re.search(r"(?:^|[ ._-])(?:demo|preview|showcase)\.gif$", entry.name, re.IGNORECASE)
        ]
        if named_gifs and not any(preview.media_type == "image" for preview in previews):
            poster = min(named_gifs, key=lambda entry: (entry.name.casefold(), entry.name))
            previews.insert(0, DiscoveredPreview("image", Path(poster.path).relative_to(root).as_posix(), is_primary=True))
        return _build_platform_bundle(
            root, directory, relative,
            pkg_format=pkg_fmt, kind=pkg_kind, category_slug="motion-video",
            applications=pkg_apps, reason="motion_project_bundle", config=config,
            platform_meta={"ecosystem": "motion", "project_format": pkg_fmt},
            previews_override=previews,
            files=files,
        )

    # 5. Webfont Kit Bundle (folder named *webfont* with font files, or .woff/.woff2/.eot + .css/.html/.svg kit)
    file_exts = [os.path.splitext(f.name)[1].casefold() for f in files]
    file_ext_set = set(file_exts)
    is_webfont_name = "webfont" in name_low or "web-font" in name_low or "web_font" in name_low
    has_webfont_files = bool(file_ext_set & _WEBFONT_EXTS)
    only_webfont_contents = bool(files) and all(
        ext in (_FONT_ALL_EXTS | _WEBFONT_SUPPORT_EXTS) for ext in file_ext_set
    )
    if (is_webfont_name and (file_ext_set & _FONT_ALL_EXTS)) or (
        not dirs and has_webfont_files and (file_ext_set & {".css", ".html", ".htm", ".svg"}) and only_webfont_contents
    ):
        lead_font = next(
            (f for f in files if os.path.splitext(f.name)[1].casefold() in {".otf", ".ttf", ".ttc"}),
            None,
        )
        lead_fmt = os.path.splitext(lead_font.name)[1].casefold().lstrip(".") if lead_font else "woff2"
        return _build_platform_bundle(
            root, directory, relative,
            pkg_format=lead_fmt, kind="font", category_slug="fonts",
            applications=(), reason="webfont_kit", config=config,
            platform_meta={
                "ecosystem": "typography",
                "bundle_type": "webfont_kit",
                "lead_font_relative_path": (directory / lead_font.name).relative_to(root).as_posix() if lead_font else None,
            },
            previews_override=[],
            version_label="Webfont Kit",
            files=files,
        )

    # 6. Blender / 3D Asset Pack (scene file + companion textures/maps subfolder, compact pack depth)
    if dirs and len(dirs) <= 6 and (dir_names_lower & _DCC_TEXTURE_SUBDIRS):
        scene_lead = next(
            (
                _DCC_3D_SCENE_EXTS[os.path.splitext(f.name)[1].casefold()]
                for f in files
                if os.path.splitext(f.name)[1].casefold() in _DCC_3D_SCENE_EXTS
            ),
            None,
        )
        non_tex_dirs = [d for d in dirs if d.name.casefold() not in (_DCC_TEXTURE_SUBDIRS | {"renders", "render", "preview", "previews", "source", "fbx", "obj"})]
        if scene_lead is not None and not non_tex_dirs:
            pkg_fmt, pkg_apps = scene_lead
            return _build_platform_bundle(
                root, directory, relative,
                pkg_format=pkg_fmt, kind="model", category_slug="3d-models",
                applications=pkg_apps, reason="dcc_3d_pack", config=config,
                platform_meta={"ecosystem": pkg_apps[0] if pkg_apps else "3d", "scene_format": pkg_fmt},
                files=files,
            )

    # 7. PBR Material Pack (leaf folder of texture maps sharing a common base stem + >= 2 coherent PBR roles)
    if not dirs and 2 <= len(files) <= 16:
        pbr_files = [f for f in files if os.path.splitext(f.name)[1].casefold() in _PBR_IMAGE_EXTS]
        if len(pbr_files) >= 2 and len(pbr_files) >= len(files) - 3:
            roles: dict[str, os.DirEntry] = {}
            bases: set[str] = set()
            for entry in pbr_files:
                role = detect_texture_map_role(entry.name)
                if role:
                    base = _pbr_base_stem(entry.name)
                    if base:
                        bases.add(base)
                    if role not in roles:
                        roles[role] = entry
            # Require a common base stem (or at most 1 distinct base) so unrelated texture sets stay separate.
            if len(roles) >= 2 and len(bases) <= 1 and ({"albedo", "normal"} & set(roles)):
                cover_entry = (
                    roles.get("albedo")
                    or next((f for f in pbr_files if "preview" in f.name.casefold() or "thumb" in f.name.casefold()), None)
                    or pbr_files[0]
                )
                cover_rel = (directory / cover_entry.name).relative_to(root).as_posix()
                cover_ext = os.path.splitext(cover_entry.name)[1].casefold()
                previews = [DiscoveredPreview("image", cover_rel, True)] if cover_ext in IMAGE_EXTENSIONS else []
                return _build_platform_bundle(
                    root, directory, relative,
                    pkg_format="pbr_material", kind="material_project", category_slug="materials",
                    applications=("blender", "unreal", "unity"),
                    reason="pbr_material_pack", config=config,
                    platform_meta={"ecosystem": "pbr", "map_roles": sorted(roles.keys()), "base_stem": next(iter(bases), "")},
                    extra_meta={"pbr_maps": {role: entry.name for role, entry in sorted(roles.items())}},
                    previews_override=previews,
                    version_label=f"PBR Material ({len(pbr_files)} maps)",
                    files=files,
                )

    # 8. Trusted local product manifest pack (product.json / manifest.json / package.json + coherent creative leaves)
    if file_names_lower & {"product.json", "manifest.json", "package.json"}:
        video_exts = {".mov", ".mp4", ".mxf", ".mkv", ".avi", ".webm"}
        audio_exts = {".wav", ".flac", ".mp3", ".ogg", ".aiff", ".m4a"}
        model_exts = {".fbx", ".glb", ".gltf", ".obj", ".blend", ".usd", ".usdz", ".abc"}
        media_files = [f for f in files if os.path.splitext(f.name)[1].casefold() in (video_exts | audio_exts | model_exts | _PBR_IMAGE_EXTS)]
        if media_files or dirs:
            exts_present = {os.path.splitext(f.name)[1].casefold() for f in media_files}
            if exts_present & video_exts:
                fmt, kind, cat, apps = "mov", "video_collection", "motion-video", ()
            elif exts_present & audio_exts:
                fmt, kind, cat, apps = "wav", "audio_pack", "audio", ()
            elif exts_present & model_exts:
                fmt, kind, cat, apps = "fbx", "model_pack", "3d-models", ("blender",)
            else:
                fmt, kind, cat, apps = "pack", "product", "miscellaneous", ()
            return _build_platform_bundle(
                root, directory, relative,
                pkg_format=fmt, kind=kind, category_slug=cat,
                applications=apps, reason="local_manifest_pack", config=config,
                platform_meta={"ecosystem": "local_manifest", "manifest_present": True},
                files=files,
            )

    return None
