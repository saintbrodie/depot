"""Read-only mixed inventory with corroborated Unreal boundaries."""

from __future__ import annotations

import hashlib
import json
import os
import posixpath
import re
import stat
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, replace
from pathlib import Path, PurePosixPath
from typing import Any

from app.config import get_settings
from app.core.path_guard import PathSecurityError, normalize_relative_path
from app.services.creative_formats import classify_file, file_extension, infer_creative_category, software_extension
from app.services.descriptors import DescriptorInfo, clean_asset_title, is_epic_vault_manifest, parse_ue_descriptor, slugify
from app.services.discovery import (
    DEFAULT_DISCOVERY_CONFIG, DEFAULT_RUNTIME_EXCLUDE_NAMES, DESCRIPTOR_EXTENSIONS, MULTIPART_CONT_RE, RAR_PART_CONT_RE,
    UE_CONTENT_SUBDIRS, DiscoveryTraversal,
    DiscoveredAsset, DiscoveredPreview, DiscoveredVersion, TraversalStopped, _build_asset_from_archive_group,
    _build_asset_from_directory, _collect_local_previews, _compute_fingerprint, _fast_scandir_size,
    _group_files_and_archives, _scan_dir_children, _unsafe_source_entry, merge_discovery_config,
)
from app.services.folder_delivery import BundleError
from app.services.handler_contracts import (
    AssetHandler, DiscoveryRequest, DiscoveryResult, GroupResult, ReadOnlyLibrary, RelationshipObservation,
    ScanStatus,
)
from app.services.photography import PHOTO_FORMATS, PhotographyHandler, _photo_item
from app.services.zip_members import inspect_zip

_HEADER_LIMIT = 64 * 1024
_UNREAL_MAGIC = (b"\xc1\x83\x2a\x9e", b"\x9e\x2a\x83\xc1")
_UNREAL_PAYLOAD_EXTS = frozenset({".uasset", ".umap"})
_MOTION_PROJECT_EXTS = {".aep": ("aep", "motion_project", ("adobe-after-effects",)),
                        ".aepx": ("aepx", "motion_project", ("adobe-after-effects",)),
                        ".aet": ("aet", "motion_project", ("adobe-after-effects",)),
                        ".prproj": ("prproj", "video_project", ("adobe-premiere-pro",))}
_MOTION_FOOTAGE_DIRS = frozenset({
    "(footage)", "footage", "sourceimages", "pre-rendered elements", "prerendered elements",
})
_MACOS_PACKAGE_BUNDLES = {
    ".key": ("key", "document", "documents-templates", ("apple-iwork",)),
    ".pages": ("pages", "document", "documents-templates", ("apple-iwork",)),
    ".numbers": ("numbers", "document", "documents-templates", ("apple-iwork",)),
    ".fcpbundle": ("fcpbundle", "video_project", "motion-video", ("final-cut-pro",)),
    ".logicx": ("logicx", "audio", "audio", ("logic-pro",)),
}
_SEQUENCE_EXTS = frozenset({"png", "jpg", "jpeg", "tga", "tif", "tiff", "exr", "bmp", "webp"})
_SEQUENCE_FRAME_RE = re.compile(r"^(?P<prefix>.+?)[ _.-]?(?P<num>\d{3,6})$")
_CAMERA_ROLL_PREFIXES = frozenset({
    "img", "dsc", "dscn", "dscf", "pxl", "mvimg", "crw", "_mg", "mg", "dcim", "photo", "pic",
})
_MIN_SEQUENCE_FRAMES = 8
_MTL_MAP_DIRECTIVES = frozenset({
    "map_kd", "map_ka", "map_ks", "map_ns", "map_d", "map_bump", "bump", "norm", "map_pr", "map_pm",
})
_PROXY_RE = re.compile(r"[ ._-]proxy(?:[ ._-]?\d+)?$", re.IGNORECASE)
_SCREENSHOT_RE = re.compile(r"[ ._-](?:screenshot|preview|render|thumb(?:nail)?)(?:[ ._-]?\d+)?$", re.IGNORECASE)


def _resolve_relative_ref(base_dir: str, reference: str) -> str | None:
    cleaned = reference.strip()
    if not cleaned or len(cleaned) > 1024 or ":" in cleaned or "\\" in cleaned or cleaned.startswith("/"):
        return None
    joined = f"{base_dir}/{cleaned}" if base_dir and base_dir != "." else cleaned
    folded = posixpath.normpath(joined)
    if folded in ("", ".") or folded.startswith("/") or folded == ".." or folded.startswith("../"):
        return None
    try:
        return normalize_relative_path(folded) or None
    except PathSecurityError:
        return None


def _extract_referenced_paths(relative: str, extension: str, sample: bytes, *, complete: bool) -> list[str]:
    base_dir = PurePosixPath(relative).parent.as_posix()
    candidates: list[str] = []
    if extension == "gltf" and complete:
        try:
            data = json.loads(sample)
        except (ValueError, UnicodeError, RecursionError):
            return []
        images = data.get("images") if isinstance(data, dict) else None
        if isinstance(images, list):
            for entry in images[:64]:
                if isinstance(entry, dict) and isinstance(entry.get("uri"), str):
                    uri = entry["uri"]
                    if uri.startswith("data:") or "://" in uri:
                        continue
                    candidates.append(uri)
    elif extension == "mtl":
        text = sample.decode("utf-8", errors="replace")
        for line in text.splitlines()[:512]:
            stripped = line.strip()
            if not stripped or stripped.startswith("#"):
                continue
            parts = stripped.split()
            if len(parts) >= 2 and parts[0].casefold() in _MTL_MAP_DIRECTIVES:
                candidates.append(parts[-1])
    resolved: set[str] = set()
    for candidate in candidates:
        target = _resolve_relative_ref(base_dir, candidate)
        if target is not None:
            resolved.add(target)
        if len(resolved) >= 32:
            break
    return sorted(resolved)


def _match_key(value: str, *, case_sensitive: bool | None = None) -> str:
    cs = (os.name != "nt") if case_sensitive is None else case_sensitive
    return value if cs else value.lower()


def _under(path: str, parent: str, *, case_sensitive: bool | None = None) -> bool:
    path_k = _match_key(path, case_sensitive=case_sensitive)
    parent_k = _match_key(parent, case_sensitive=case_sensitive)
    return path_k == parent_k or path_k.startswith(parent_k + "/")


@dataclass(frozen=True, slots=True)
class AutomaticOptions:
    exclude_paths: tuple[str, ...]
    allow_software: bool
    hint: str
    subtree_hints: tuple[tuple[str, str], ...]
    exclude_runtime_dirs: bool = True
    exclude_dir_names: tuple[str, ...] = ()
    case_sensitive: bool | None = None
    mount_sentinel: str | None = None

    @property
    def is_case_sensitive(self) -> bool:
        if isinstance(self.case_sensitive, bool):
            return self.case_sensitive
        return os.name != "nt"

    @classmethod
    def from_config(cls, config: dict[str, Any]) -> AutomaticOptions:
        raw = config.get("exclude_paths", [])
        if not isinstance(raw, list) or len(raw) > 64 or any(not isinstance(path, str) for path in raw):
            raise ValueError("Automatic exclusions must be a list of up to 64 relative paths.")
        normalized = tuple(dict.fromkeys(normalize_relative_path(path) for path in raw))
        if any(not path or len(path) > 1024 for path in normalized):
            raise ValueError("Each exclusion must specify a relative file or folder within the connection.")
        allow_software = config.get("allow_software", False)
        if not isinstance(allow_software, bool):
            raise ValueError("The software inventory option must be true or false.")
        exclude_runtime_dirs = config.get("exclude_runtime_dirs", True)
        if not isinstance(exclude_runtime_dirs, bool):
            raise ValueError("The runtime folder exclusion option must be true or false.")
        case_sensitive = config.get("case_sensitive", None)
        if case_sensitive is not None and not isinstance(case_sensitive, bool):
            raise ValueError("The case_sensitive option must be true, false, or omitted.")
        raw_sentinel = config.get("mount_sentinel", None)
        mount_sentinel: str | None = None
        if raw_sentinel is not None:
            if not isinstance(raw_sentinel, str):
                raise ValueError("mount_sentinel must be a relative path string or omitted.")
            trimmed = raw_sentinel.strip()
            if trimmed:
                mount_sentinel = normalize_relative_path(trimmed)
                if not mount_sentinel or len(mount_sentinel) > 256:
                    raise ValueError("mount_sentinel must be a non-empty relative path up to 256 characters.")
        raw_dir_names = config.get("exclude_dir_names", [])
        if not isinstance(raw_dir_names, list) or len(raw_dir_names) > 64 or any(not isinstance(n, str) for n in raw_dir_names):
            raise ValueError("Excluded folder names must be a list of up to 64 names.")
        clean_dir_names: list[str] = []
        for entry in raw_dir_names:
            name = entry.strip()
            if not name or "/" in name or "\\" in name or name in (".", "..") or len(name) > 128:
                raise ValueError("Each excluded folder name must be a single path segment.")
            clean_dir_names.append(name)
        hint = config.get("discovery_hint", "automatic")
        raw_hints = config.get("subtree_hints", {})
        if hint not in ("automatic", "unreal") or not isinstance(raw_hints, dict) or len(raw_hints) > 64:
            raise ValueError("Choose Automatic or Unreal discovery hints for up to 64 source-relative subtrees.")
        eff_cs = case_sensitive if isinstance(case_sensitive, bool) else (os.name != "nt")
        hints = {}
        for path, mode in raw_hints.items():
            if not isinstance(path, str):
                raise ValueError("Subtree hints must use source-relative text paths.")
            relative = normalize_relative_path(path)
            if not relative or mode not in ("automatic", "unreal") or len(relative) > 1024:
                raise ValueError("Each subtree hint needs a valid relative path and discovery mode.")
            key = _match_key(relative, case_sensitive=eff_cs)
            if key in hints:
                raise ValueError("Subtree hints must use distinct source-relative paths.")
            hints[key] = (relative, mode)
        return cls(
            normalized, allow_software, hint,
            tuple(sorted(hints.values(), key=lambda rule: -len(rule[0]))),
            exclude_runtime_dirs=exclude_runtime_dirs,
            exclude_dir_names=tuple(dict.fromkeys(clean_dir_names)),
            case_sensitive=case_sensitive,
            mount_sentinel=mount_sentinel,
        )

    def excludes(self, relative: str) -> bool:
        cs = self.is_case_sensitive
        return any(_under(relative, path, case_sensitive=cs) for path in self.exclude_paths)

    def excludes_dir_name(self, name: str) -> bool:
        folded = name.casefold()
        if self.exclude_runtime_dirs and any(folded == item.casefold() for item in DEFAULT_RUNTIME_EXCLUDE_NAMES):
            return True
        return any(folded == item.casefold() for item in self.exclude_dir_names)

    def has_excluded_descendant(self, relative: str) -> bool:
        cs = self.is_case_sensitive
        return any(_under(path, relative, case_sensitive=cs) for path in self.exclude_paths)

    def hint_for(self, relative: str) -> str:
        cs = self.is_case_sensitive
        return next((hint for path, hint in self.subtree_hints if _under(relative, path, case_sensitive=cs)), self.hint)


def _recognize_unreal_zip(path: Path) -> bool:
    """A generic archive is only an Unreal package with project structure in its index."""
    try:
        with path.open("rb") as source:
            members = inspect_zip(source, "discovery")
    except (BundleError, OSError):
        return False
    content_roots = set()
    descriptor_roots = set()
    for member in members:
        item = PurePosixPath(member.name)
        if item.suffix.casefold() in DESCRIPTOR_EXTENSIONS:
            descriptor_roots.add(item.parent)
        elif item.suffix.casefold() in {".uasset", ".umap"}:
            for parent in item.parents:
                if parent.name.casefold() == "content":
                    content_roots.add(parent.parent)
    return bool(content_roots & descriptor_roots)


def _contiguous_parts(paths: list[os.DirEntry]) -> list[os.DirEntry]:
    numbered = []
    for entry in paths:
        part = MULTIPART_CONT_RE.match(entry.name) or RAR_PART_CONT_RE.match(entry.name)
        if part is None:
            return []
        numbered.append((int(part.group("part")), entry))
    numbered.sort(key=lambda item: item[0])
    if [number for number, _ in numbered] != list(range(1, len(numbered) + 1)):
        return []
    return [entry for _, entry in numbered]


def _dir_contains_unreal_payload(
    directory: Path, *, max_depth: int = 4, max_entries: int = 128,
) -> bool:
    """Bounded read-only probe checking whether a subtree holds valid Unreal binary .uasset/.umap files."""
    stack: list[tuple[Path, int]] = [(directory, 0)]
    checked = 0
    while stack and checked < max_entries:
        cur, depth = stack.pop()
        try:
            with os.scandir(str(cur)) as it:
                for entry in it:
                    checked += 1
                    if checked > max_entries:
                        return False
                    try:
                        if _unsafe_source_entry(entry):
                            continue
                        if entry.is_file(follow_symlinks=False):
                            ext = os.path.splitext(entry.name)[1].casefold()
                            if ext in _UNREAL_PAYLOAD_EXTS:
                                with open(entry.path, "rb") as handle:
                                    if handle.read(4) in _UNREAL_MAGIC:
                                        return True
                        elif depth < max_depth and entry.is_dir(follow_symlinks=False):
                            stack.append((Path(entry.path), depth + 1))
                    except OSError:
                        continue
        except OSError:
            continue
    return False


def _classify_loose(
    reader: ReadOnlyLibrary,
    request: DiscoveryRequest,
    relative: str,
    *,
    verified_entry: os.DirEntry | None = None,
    verified_dir: Path | None = None,
) -> DiscoveredAsset:
    if verified_entry is not None and verified_dir is not None:
        # Parent directory was already resolved under root and entry was vetted by _scan_dir_children.
        path = verified_dir / verified_entry.name
        info = path.lstat()
        if stat.S_ISLNK(info.st_mode) or (
            os.name == "nt" and getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
        ):
            raise PathSecurityError("Linked sources are outside the reader's scope.")
    else:
        path = reader.resolve_path(relative)
        info = path.lstat()
    if not stat.S_ISREG(info.st_mode):
        raise PathSecurityError("Source is no longer a regular file.")
    max_sample = min(_HEADER_LIMIT, request.limits.max_input_bytes or _HEADER_LIMIT)
    extension = file_extension(path.name)
    # Only structured text formats need a longer header. Other probes use signature bytes.
    needs_longer = extension in {"json", "gltf", "mtl"}
    sample_limit = max_sample if needs_longer else min(32, max_sample)
    with path.open("rb") as stream:
        sample = stream.read(sample_limit)
        complete = len(sample) == info.st_size
        result = classify_file(path.name, sample, complete=complete)
        creative_info: dict[str, Any] = {
            "kind": result.kind, "format": result.format, "applications": result.applications,
            "confidence": result.confidence, "extension": extension[:64], "revision": "1",
        }
        referenced = _extract_referenced_paths(relative, extension, sample, complete=complete)
        if referenced:
            creative_info["referenced_paths"] = referenced
        classification = {
            "discovery_reason": result.evidence,
            "creative": creative_info,
        }
        if result.format == extension:
            photo = _photo_item(path, relative, info, request.limits, stream=stream)
            if photo is not None:
                photo_meta = photo.technical_metadata.get("photography")
                cat_slug, subcat = infer_creative_category(
                    relative, photo.kind, photo.package_format, photo_meta=photo_meta,
                )
                return replace(
                    photo,
                    category_slug=cat_slug,
                    subcategory=subcat,
                    technical_metadata={**photo.technical_metadata, **classification},
                    applications=result.applications,
                )

    after = path.lstat()
    if (after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns) != (
        info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns,
    ):
        raise OSError("Source changed during discovery")
    fingerprint = _compute_fingerprint(relative, info.st_mtime, info.st_size,
                                       f"automatic:1:{info.st_mtime_ns}:{result.format}")
    cat_slug, subcat = infer_creative_category(relative, result.kind, result.format)
    return DiscoveredAsset(
        relative_path=relative, title=path.stem, original_name=path.name, slug=slugify(path.stem),
        category_slug=cat_slug, subcategory=subcat, package_format=result.format,
        total_size_bytes=info.st_size, file_count=1, source_mtime=info.st_mtime,
        content_fingerprint=fingerprint, technical_metadata=classification,
        versions=[DiscoveredVersion(result.format.upper(), None, result.format, relative, [relative],
                                    info.st_size, info.st_mtime, True)],
        kind=result.kind, handler_id="automatic", applications=result.applications,
    )


def _extract_image_sequences(
    root: Path,
    directory: Path,
    loose: list[os.DirEntry],
) -> tuple[list[DiscoveredAsset], list[os.DirEntry]]:
    """Collapse contiguous numbered render/VFX frame sequences (>= 8 frames) into one asset card."""
    if len(loose) < _MIN_SEQUENCE_FRAMES:
        return [], loose

    buckets: dict[tuple[str, str], list[tuple[int, str, os.DirEntry]]] = defaultdict(list)
    non_candidates: list[os.DirEntry] = []

    for entry in loose:
        ext = file_extension(entry.name)
        if ext not in _SEQUENCE_EXTS:
            non_candidates.append(entry)
            continue
        stem = os.path.splitext(entry.name)[0]
        match = _SEQUENCE_FRAME_RE.match(stem)
        if not match:
            non_candidates.append(entry)
            continue
        raw_prefix = match.group("prefix").strip(" _.-")
        num_str = match.group("num")
        if not raw_prefix or raw_prefix.casefold() in _CAMERA_ROLL_PREFIXES:
            non_candidates.append(entry)
            continue
        buckets[(raw_prefix.casefold(), ext)].append((int(num_str), raw_prefix, entry))

    sequences: list[DiscoveredAsset] = []
    remaining: list[os.DirEntry] = list(non_candidates)

    for (_prefix_key, ext), items in sorted(buckets.items()):
        if len(items) < _MIN_SEQUENCE_FRAMES:
            remaining.extend(entry for _, _, entry in items)
            continue
        items.sort(key=lambda t: (t[0], t[2].name.casefold()))
        frame_nums = [t[0] for t in items]
        span = frame_nums[-1] - frame_nums[0]
        # Require dense/contiguous frame numbering (not random unrelated IDs)
        if len(set(frame_nums)) < _MIN_SEQUENCE_FRAMES or span > len(items) * 3:
            remaining.extend(entry for _, _, entry in items)
            continue

        total_bytes = 0
        latest_mtime: float | None = None
        valid_entries: list[tuple[int, str, os.DirEntry]] = []
        for frame_num, raw_prefix, entry in items:
            try:
                st = entry.stat(follow_symlinks=False)
                total_bytes += st.st_size
                if latest_mtime is None or st.st_mtime > latest_mtime:
                    latest_mtime = st.st_mtime
                valid_entries.append((frame_num, raw_prefix, entry))
            except OSError:
                continue
        if len(valid_entries) < _MIN_SEQUENCE_FRAMES:
            remaining.extend(entry for _, _, entry in items)
            continue

        # Pick the middle frame for representative thumbnail (avoids black fade-in on frame 0000/0001).
        first_entry = valid_entries[0][2]
        last_entry = valid_entries[-1][2]
        mid_entry = valid_entries[len(valid_entries) // 2][2]
        mid_rel = (directory / mid_entry.name).relative_to(root).as_posix()
        display_prefix = clean_asset_title(valid_entries[0][1]) or valid_entries[0][1]
        count = len(valid_entries)
        frame_range = f"{valid_entries[0][0]}-{valid_entries[-1][0]}"
        title = f"{display_prefix} ({count:,} frames)"
        fingerprint = _compute_fingerprint(
            mid_rel,
            latest_mtime,
            total_bytes,
            f"image_sequence:1:{count}:{first_entry.name}:{last_entry.name}",
        )
        previews = [DiscoveredPreview("image", mid_rel, True)] if ext in PHOTO_FORMATS else []
        cat_slug, subcat = infer_creative_category(mid_rel, "image_sequence", ext)
        sequences.append(
            DiscoveredAsset(
                relative_path=mid_rel,
                title=title,
                original_name=f"{display_prefix} [{frame_range}].{ext}",
                slug=slugify(display_prefix),
                category_slug=cat_slug,
                subcategory=subcat,
                package_format=ext,
                total_size_bytes=total_bytes,
                file_count=count,
                source_mtime=latest_mtime,
                content_fingerprint=fingerprint,
                technical_metadata={
                    "discovery_reason": "image_sequence",
                    "creative": {
                        "kind": "image_sequence",
                        "format": ext,
                        "applications": (),
                        "confidence": "high",
                        "extension": ext,
                        "revision": "1",
                    },
                    "sequence": {
                        "frame_count": count,
                        "first_frame": first_entry.name,
                        "last_frame": last_entry.name,
                        "middle_frame": mid_entry.name,
                        "frame_range": frame_range,
                    },
                },
                versions=[
                    DiscoveredVersion(
                        f"{ext.upper()} Sequence ({count:,} frames)",
                        None,
                        ext,
                        mid_rel,
                        [mid_rel],
                        total_bytes,
                        latest_mtime,
                        True,
                    )
                ],
                previews=previews,
                kind="image_sequence",
                handler_id="automatic",
                applications=(),
            )
        )

    remaining.sort(key=lambda e: e.name.lower())
    return sequences, remaining


def _build_creative_bundle_asset(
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
) -> DiscoveredAsset:
    """Build a single pack/bundle DiscoveredAsset for a corroborated non-Unreal project directory."""
    rel_parts = relative.split("/")
    subcat = rel_parts[0] if len(rel_parts) >= 2 else None
    title = clean_asset_title(directory.name) or directory.name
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
    previews = _collect_local_previews(directory, root, max_depth=2, cfg=config)
    fingerprint = _compute_fingerprint(relative, st.st_mtime, total_size, f"{reason}:{pkg_format}:{file_count}")
    return DiscoveredAsset(
        relative_path=relative,
        title=title,
        original_name=directory.name,
        slug=slugify(title),
        category_slug=category_slug,
        subcategory=subcat,
        package_format=pkg_format,
        total_size_bytes=total_size,
        file_count=max(1, file_count),
        source_mtime=st.st_mtime,
        content_fingerprint=fingerprint,
        technical_metadata={
            "discovery_reason": reason,
            "size_truncated": size_truncated,
            "creative": {
                "kind": kind,
                "format": pkg_format,
                "applications": applications,
                "confidence": "high",
                "extension": pkg_format,
                "revision": "1",
            },
        },
        versions=[
            DiscoveredVersion(
                f"{pkg_format.upper()} Package",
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
        kind=kind,
        handler_id="automatic",
        applications=applications,
    )


class AutomaticDiscoveryHandler(AssetHandler):
    handler_id = "automatic"
    revision = "1"

    def __init__(self, config: dict[str, Any], max_items: int | None):
        self.options = AutomaticOptions.from_config(config)
        self.config = config
        self.max_items = max_items

    def discover(self, reader: ReadOnlyLibrary, request: DiscoveryRequest) -> DiscoveryResult:
        return self._scan(reader, request, None)

    def discover_one(self, reader: ReadOnlyLibrary, request: DiscoveryRequest, relative_path: str) -> DiscoveryResult:
        return self._scan(reader, request, normalize_relative_path(relative_path))

    def group(
        self, assets: tuple[DiscoveredAsset, ...], prior_links: tuple[RelationshipObservation, ...] = (),
    ) -> GroupResult:
        relationships = list(PhotographyHandler().group(assets, prior_links).relationships)
        cs = self.options.is_case_sensitive
        by_path = {_match_key(asset.relative_path, case_sensitive=cs): asset for asset in assets}
        by_folder: dict[str, list[DiscoveredAsset]] = defaultdict(list)
        for asset in assets:
            by_folder[_match_key(PurePosixPath(asset.relative_path).parent.as_posix(), case_sensitive=cs)].append(asset)

        def _make_rel(
            parent: DiscoveredAsset, child: DiscoveredAsset, role: str, evidence: str, confidence: float,
        ) -> RelationshipObservation:
            digest = hashlib.sha256("\0".join((
                parent.relative_path, child.relative_path, role,
                parent.content_fingerprint, child.content_fingerprint, evidence,
            )).encode("utf-8")).hexdigest()
            return RelationshipObservation(
                parent_key=parent.relative_path, child_key=child.relative_path, role=role,
                method="automatic", evidence=evidence, revision=digest,
                confidence=confidence, decision="suggested",
            )

        for asset in assets:
            refs = asset.technical_metadata.get("creative", {}).get("referenced_paths") or ()
            for ref in refs:
                target = by_path.get(_match_key(ref, case_sensitive=cs))
                if target is None or target.relative_path == asset.relative_path:
                    continue
                if target.kind in {"image", "photo", "texture"}:
                    relationships.append(_make_rel(
                        asset, target, "shared_texture", f"Referenced by {asset.original_name}", 0.75,
                    ))

        def _stem_key(asset: DiscoveredAsset) -> str:
            if asset.package_format in {"uproject", "uplugin", "vaultcache", "extracted_folder"}:
                return PurePosixPath(asset.relative_path).name.casefold()
            return PurePosixPath(asset.relative_path).stem.casefold()

        for folder_assets in by_folder.values():
            by_stem: dict[str, list[DiscoveredAsset]] = defaultdict(list)
            for candidate in folder_assets:
                if candidate.kind == "photo_sidecar":
                    continue
                stem = _stem_key(candidate)
                if _PROXY_RE.search(stem) or _SCREENSHOT_RE.search(stem):
                    continue
                by_stem[stem].append(candidate)

            for child in folder_assets:
                stem = _stem_key(child)
                if _PROXY_RE.search(stem):
                    base = _PROXY_RE.sub("", stem)
                    for parent in by_stem.get(base, ()):
                        if parent.relative_path != child.relative_path:
                            relationships.append(_make_rel(
                                parent, child, "proxy",
                                "Same folder and matching base name with proxy suffix", 0.5,
                            ))
                elif child.kind in {"image", "photo"} and _SCREENSHOT_RE.search(stem):
                    base = _SCREENSHOT_RE.sub("", stem)
                    for parent in by_stem.get(base, ()):
                        if (
                            parent.relative_path != child.relative_path
                            and parent.kind not in {"photo_sidecar", "camera_original", "photo"}
                        ):
                            relationships.append(_make_rel(
                                parent, child, "screenshot",
                                "Same folder image with matching base name and preview/screenshot suffix", 0.5,
                            ))

        deduped = {
            (rel.parent_key, rel.child_key, rel.role): rel for rel in relationships
        }
        return GroupResult(
            assets, tuple(sorted(deduped.values(), key=lambda rel: (rel.parent_key, rel.child_key, rel.role))),
        )

    def _scan(
        self, reader: ReadOnlyLibrary, request: DiscoveryRequest, target: str | None,
    ) -> DiscoveryResult:
        root = reader.configured_root
        traversal = DiscoveryTraversal(root, request)
        assets: list[DiscoveredAsset] = []
        warnings: list[str] = []
        config = merge_discovery_config(self.config)
        config.update(
            _traversal=traversal,
            _exclude_source=lambda path: self.options.excludes(path.relative_to(root).as_posix()),
            ignore_names=DEFAULT_DISCOVERY_CONFIG["ignore_names"],
            ignore_globs=DEFAULT_DISCOVERY_CONFIG["ignore_globs"],
        )
        start = "" if target is not None else request.subtree
        scoped_reader = ReadOnlyLibrary(reader.library_id, root)
        pending = [start]
        raw_conc = self.config.get("scan_concurrency")
        try:
            concurrency = max(1, min(16, int(raw_conc if raw_conc is not None else get_settings().scan_concurrency)))
        except (TypeError, ValueError):
            concurrency = 1
        pool = ThreadPoolExecutor(max_workers=concurrency) if concurrency > 1 and target is None and self.max_items is None else None

        def append(asset: DiscoveredAsset) -> None:
            if self.max_items is not None and len(assets) >= self.max_items:
                traversal.gap(root / asset.relative_path, "sample_limit")
                raise TraversalStopped(ScanStatus.PARTIAL)
            assets.append(asset)
            traversal.note_asset(asset.relative_path)

        def _probe_loose_file(
            entry: os.DirEntry, verified_dir: Path,
        ) -> tuple[str, Path, DiscoveredAsset | str]:
            path = Path(entry.path)
            relative = path.relative_to(root).as_posix()
            if software_extension(entry.name) and not self.options.allow_software:
                return ("exclude", path, "software_disabled")
            try:
                item = _classify_loose(
                    scoped_reader, request, relative, verified_entry=entry, verified_dir=verified_dir,
                )
                if item.package_format == "zip" and path.suffix.casefold() == ".zip" and _recognize_unreal_zip(path):
                    item = replace(_build_asset_from_archive_group(root, entry.name, [entry], config),
                                   handler_id="unreal", applications=("unreal",))
                    item.technical_metadata["discovery_reason"] = "unreal_archive_structure"
                return ("asset", path, item)
            except PathSecurityError:
                return ("exclude", path, "linked_or_unsafe_source")
            except OSError:
                return ("gap", path, "source_unreadable")

        def discover_file(entry: os.DirEntry, verified_dir: Path) -> None:
            path = Path(entry.path)
            relative = path.relative_to(root).as_posix()
            if target is not None and relative != target:
                return
            kind_res, res_path, payload = _probe_loose_file(entry, verified_dir)
            if kind_res == "asset":
                append(payload)  # type: ignore[arg-type]
            elif kind_res == "exclude":
                traversal.exclude(res_path, str(payload))
            else:
                traversal.gap(res_path, str(payload))

        def _collapse_unreal_dir(
            directory: Path, relative: str, descriptor: DescriptorInfo | None, reason: str,
        ) -> None:
            if target is not None and target != relative:
                traversal.exclude(directory, "inside_other_package")
                return
            item = _build_asset_from_directory(
                root, directory, relative.split("/"), descriptor, [], reason, config, warnings,
            )
            append(replace(item, handler_id="unreal", applications=("unreal",)))

        def walk(relative: str) -> None:
            traversal.note_dir(relative)
            directory = scoped_reader.resolve_path(relative)
            dirs, files = _scan_dir_children(directory, config)
            if relative and not self.options.has_excluded_descendant(relative):
                descriptor = None
                for entry in files:
                    path = Path(entry.path)
                    if path.suffix.casefold() not in DESCRIPTOR_EXTENSIONS:
                        continue
                    try:
                        if entry.stat(follow_symlinks=False).st_size > _HEADER_LIMIT:
                            continue
                        detected = parse_ue_descriptor(directory / entry.name)
                    except (AttributeError, TypeError, ValueError, RecursionError):
                        continue
                    except OSError:
                        traversal.gap(path, "descriptor_unreadable")
                        continue
                    if detected and detected.raw_summary and (
                        detected.engine_version or detected.modules or detected.plugins
                        or any(child.name.casefold() == "content" for child in dirs)
                    ):
                        descriptor = detected
                        break
                if descriptor:
                    _collapse_unreal_dir(directory, relative, descriptor, "unreal_descriptor")
                    return

                dir_names_lower = {d.name.casefold() for d in dirs}
                file_names_lower = {f.name.casefold() for f in files}

                # Corroborated macOS package bundles (.key, .pages, .numbers, .fcpbundle, .logicx).
                dir_suffix = os.path.splitext(directory.name)[1].casefold()
                if dir_suffix in _MACOS_PACKAGE_BUNDLES and (dirs or files):
                    pkg_fmt, pkg_kind, pkg_cat, pkg_apps = _MACOS_PACKAGE_BUNDLES[dir_suffix]
                    if target is not None and target != relative:
                        traversal.exclude(directory, "inside_other_package")
                        return
                    append(_build_creative_bundle_asset(
                        root, directory, relative,
                        pkg_format=pkg_fmt, kind=pkg_kind, category_slug=pkg_cat,
                        applications=pkg_apps, reason="macos_package_bundle", config=config,
                    ))
                    return

                # Corroborated Motion / Video Template Pack (.aep/.aet/.prproj + (Footage)/ or Footage/).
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
                    if target is not None and target != relative:
                        traversal.exclude(directory, "inside_other_package")
                        return
                    append(_build_creative_bundle_asset(
                        root, directory, relative,
                        pkg_format=pkg_fmt, kind=pkg_kind, category_slug="motion-video",
                        applications=pkg_apps, reason="motion_project_bundle", config=config,
                    ))
                    return

                # Corroborated Epic VaultCache package: data/ + valid JSON manifest.
                if "data" in dir_names_lower and "manifest" in file_names_lower:
                    manifest_entry = next(f for f in files if f.name.casefold() == "manifest")
                    if is_epic_vault_manifest(directory / manifest_entry.name):
                        vault_desc = DescriptorInfo(descriptor_type="vaultcache", file_name=manifest_entry.name)
                        _collapse_unreal_dir(directory, relative, vault_desc, "unreal_vaultcache")
                        return

                # Corroborated extracted Unreal Content/ pack verified by binary .uasset/.umap magic header.
                if "content" in dir_names_lower:
                    content_dir = next(d for d in dirs if d.name.casefold() == "content")
                    if _dir_contains_unreal_payload(Path(content_dir.path)):
                        _collapse_unreal_dir(directory, relative, None, "unreal_content_structure")
                        return

                # Corroborated extracted Unreal pack with multiple UE content subdirectories (Meshes, Materials, Maps, ...).
                ue_subdir_hits = dir_names_lower & UE_CONTENT_SUBDIRS
                if len(ue_subdir_hits) >= 2:
                    matching_dirs = [d for d in dirs if d.name.casefold() in ue_subdir_hits]
                    if any(_dir_contains_unreal_payload(Path(d.path), max_depth=3, max_entries=64) for d in matching_dirs[:4]):
                        _collapse_unreal_dir(directory, relative, None, "unreal_content_structure")
                        return

                if self.options.hint_for(relative) == "unreal":
                    # Treat a leaf of Unreal payload files as a package only with a matching header.
                    if not dirs and files and all(
                        Path(entry.name).suffix.casefold() in {".uasset", ".umap", ".uexp", ".ubulk"}
                        for entry in files
                    ):
                        def has_unreal_header(entry: os.DirEntry) -> bool:
                            if Path(entry.name).suffix.casefold() not in _UNREAL_PAYLOAD_EXTS:
                                return False
                            try:
                                with open(directory / entry.name, "rb") as handle:
                                    return handle.read(4) in _UNREAL_MAGIC
                            except OSError:
                                return False

                        if any(has_unreal_header(entry) for entry in files):
                            _collapse_unreal_dir(directory, relative, None, "unreal_payload_hint")
                            return
                    # Also collapse hinted directories holding UE content subdirs with verified .uasset/.umap payloads.
                    elif ue_subdir_hits and any(
                        _dir_contains_unreal_payload(Path(d.path), max_depth=3, max_entries=64)
                        for d in dirs[:4]
                        if d.name.casefold() in ue_subdir_hits
                    ):
                        _collapse_unreal_dir(directory, relative, None, "unreal_payload_hint")
                        return

            archives, loose = _group_files_and_archives(files)
            for _, paths in archives:
                parts = _contiguous_parts(paths) if len(paths) > 1 else []
                if not parts:
                    loose.extend(paths)
                    continue
                relative_lead = Path(parts[0].path).relative_to(root).as_posix()
                if target is not None and relative_lead != target:
                    continue
                try:
                    item = _build_asset_from_archive_group(root, parts[0].name, parts, config)
                except OSError:
                    traversal.gap(root / relative_lead, "archive_unreadable")
                    continue
                for version in item.versions:
                    version.ue_version = None
                    version.label = version.package_format.upper()
                item.technical_metadata["discovery_reason"] = "multipart_sequence"
                append(replace(item, handler_id="automatic", kind="archive", ue_versions=[]))
            if target is None and self.max_items is None and loose:
                seq_assets, loose = _extract_image_sequences(root, directory, loose)
                for seq_asset in seq_assets:
                    append(seq_asset)

            if pool is not None and len(loose) >= 4:
                futures = [pool.submit(_probe_loose_file, entry, directory) for entry in loose]
                for fut in futures:
                    traversal.check(directory)
                    kind_res, res_path, payload = fut.result()
                    if kind_res == "asset":
                        append(payload)  # type: ignore[arg-type]
                    elif kind_res == "exclude":
                        traversal.exclude(res_path, str(payload))
                    else:
                        traversal.gap(res_path, str(payload))
            else:
                for entry in loose:
                    discover_file(entry, directory)

            html_stems = {
                os.path.splitext(f.name)[0].casefold()
                for f in files
                if os.path.splitext(f.name)[1].casefold() in {".html", ".htm"}
            }
            for child in reversed(dirs):
                child_path = Path(child.path)
                child_relative = child_path.relative_to(root).as_posix()
                if target is not None and not _under(target, child_relative):
                    continue
                if child.name.casefold().endswith("_files") and child.name[:-6].casefold() in html_stems:
                    traversal.exclude(child_path, "html_companion_dir")
                    continue
                if self.options.excludes_dir_name(child.name):
                    traversal.exclude(child_path, "excluded_runtime_dir")
                    continue
                if software_extension(child.name) and not self.options.allow_software:
                    traversal.exclude(child_path, "software_disabled")
                    continue
                pending.append(child_relative)

        try:
            if request.cursor is not None:
                traversal.gap(root / start, "cursor_unsupported")
            elif self.options.excludes(start):
                traversal.exclude(root / start, "excluded_by_connection")
            else:
                while pending:
                    relative = pending.pop()
                    try:
                        walk(relative)
                    except PathSecurityError:
                        traversal.exclude(root / relative, "linked_or_unsafe_source")
                    except (OSError, ValueError):
                        if relative == start:
                            raise
                        traversal.gap(root / relative, "directory_unreadable")
            traversal.check(root / start)
        except TraversalStopped as stopped:
            traversal.status = stopped.status
        except FileNotFoundError:
            traversal.status = ScanStatus.OFFLINE
            traversal.gap(root / start, "source_unavailable")
        except (OSError, ValueError):
            traversal.status = ScanStatus.FAILED
            traversal.gap(root / start, "source_unreadable")
        finally:
            if pool is not None:
                pool.shutdown(wait=True, cancel_futures=True)
        traversal.maybe_report(force=True)
        coverage = traversal.coverage()
        warnings.extend(f"{gap.reason}: {gap.relative_path or '.'}" for gap in coverage.gaps[:50])
        return DiscoveryResult(tuple(assets), coverage, tuple(warnings[:50]))
