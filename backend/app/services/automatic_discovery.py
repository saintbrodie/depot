"""Read-only mixed inventory with corroborated Unreal boundaries."""

from __future__ import annotations

import os
import stat
from dataclasses import dataclass, replace
from pathlib import Path, PurePosixPath
from typing import Any

from app.core.path_guard import PathSecurityError, normalize_relative_path
from app.services.creative_formats import classify_file, file_extension, software_extension
from app.services.descriptors import parse_ue_descriptor, slugify
from app.services.discovery import (
    DEFAULT_DISCOVERY_CONFIG, DESCRIPTOR_EXTENSIONS, MULTIPART_CONT_RE, RAR_PART_CONT_RE, DiscoveryTraversal,
    DiscoveredAsset, DiscoveredVersion, TraversalStopped, _build_asset_from_archive_group,
    _build_asset_from_directory, _compute_fingerprint, _group_files_and_archives, _scan_dir_children,
    merge_discovery_config,
)
from app.services.folder_delivery import BundleError
from app.services.handler_contracts import (
    AssetHandler, DiscoveryRequest, DiscoveryResult, ReadOnlyLibrary, ScanStatus,
)
from app.services.photography import _photo_item
from app.services.zip_members import inspect_zip

_HEADER_LIMIT = 64 * 1024


def _match_key(value: str) -> str:
    return value.lower() if os.name == "nt" else value


def _under(path: str, parent: str) -> bool:
    path, parent = _match_key(path), _match_key(parent)
    return path == parent or path.startswith(parent + "/")


@dataclass(frozen=True, slots=True)
class AutomaticOptions:
    exclude_paths: tuple[str, ...]
    allow_software: bool
    hint: str
    subtree_hints: tuple[tuple[str, str], ...]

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
        hint = config.get("discovery_hint", "automatic")
        raw_hints = config.get("subtree_hints", {})
        if hint not in ("automatic", "unreal") or not isinstance(raw_hints, dict) or len(raw_hints) > 64:
            raise ValueError("Choose Automatic or Unreal discovery hints for up to 64 source-relative subtrees.")
        hints = {}
        for path, mode in raw_hints.items():
            if not isinstance(path, str):
                raise ValueError("Subtree hints must use source-relative text paths.")
            relative = normalize_relative_path(path)
            if not relative or mode not in ("automatic", "unreal") or len(relative) > 1024:
                raise ValueError("Each subtree hint needs a valid relative path and discovery mode.")
            key = _match_key(relative)
            if key in hints:
                raise ValueError("Subtree hints must use distinct source-relative paths.")
            hints[key] = (relative, mode)
        return cls(normalized, allow_software, hint, tuple(sorted(hints.values(), key=lambda rule: -len(rule[0]))))

    def excludes(self, relative: str) -> bool:
        return any(_under(relative, path) for path in self.exclude_paths)

    def has_excluded_descendant(self, relative: str) -> bool:
        return any(_under(path, relative) for path in self.exclude_paths)

    def hint_for(self, relative: str) -> str:
        return next((hint for path, hint in self.subtree_hints if _under(relative, path)), self.hint)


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


def _classify_loose(
    reader: ReadOnlyLibrary, request: DiscoveryRequest, relative: str,
) -> DiscoveredAsset:
    path = reader.resolve_path(relative)
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode):
        raise PathSecurityError("Source is no longer a regular file.")
    max_sample = min(_HEADER_LIMIT, request.limits.max_input_bytes or _HEADER_LIMIT)
    # Only structured JSON needs a longer header. Other probes use signature bytes.
    sample = reader.read_header(relative, max_sample if file_extension(path.name) == "json" else min(32, max_sample))
    result = classify_file(path.name, sample, complete=len(sample) == info.st_size)
    classification = {
        "discovery_reason": result.evidence,
        "creative": {
            "kind": result.kind, "format": result.format, "applications": result.applications,
            "confidence": result.confidence, "extension": file_extension(path.name)[:64], "revision": "1",
        },
    }
    if result.format == file_extension(path.name):
        photo = _photo_item(path, relative, info, request.limits)
        if photo is not None:
            return replace(photo, technical_metadata={**photo.technical_metadata, **classification},
                           applications=result.applications)

    after = path.lstat()
    if (after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns) != (
        info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns,
    ):
        raise OSError("Source changed during discovery")
    fingerprint = _compute_fingerprint(relative, info.st_mtime, info.st_size,
                                       f"automatic:1:{info.st_mtime_ns}:{result.format}")
    return DiscoveredAsset(
        relative_path=relative, title=path.stem, original_name=path.name, slug=slugify(path.stem),
        category_slug="miscellaneous", subcategory=None, package_format=result.format,
        total_size_bytes=info.st_size, file_count=1, source_mtime=info.st_mtime,
        content_fingerprint=fingerprint, technical_metadata=classification,
        versions=[DiscoveredVersion(result.format.upper(), None, result.format, relative, [relative],
                                    info.st_size, info.st_mtime, True)],
        kind=result.kind, handler_id="automatic", applications=result.applications,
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

        def append(asset: DiscoveredAsset) -> None:
            if self.max_items is not None and len(assets) >= self.max_items:
                traversal.gap(root / asset.relative_path, "sample_limit")
                raise TraversalStopped(ScanStatus.PARTIAL)
            assets.append(asset)

        def discover_file(entry: os.DirEntry) -> None:
            path = Path(entry.path)
            relative = path.relative_to(root).as_posix()
            if target is not None and relative != target:
                return
            if software_extension(entry.name) and not self.options.allow_software:
                traversal.exclude(path, "software_disabled")
                return
            try:
                item = _classify_loose(scoped_reader, request, relative)
                if item.package_format == "zip" and path.suffix.casefold() == ".zip" and _recognize_unreal_zip(path):
                    item = replace(_build_asset_from_archive_group(root, entry.name, [entry], config),
                                   handler_id="unreal", applications=("unreal",))
                    item.technical_metadata["discovery_reason"] = "unreal_archive_structure"
                append(item)
            except PathSecurityError:
                traversal.exclude(path, "linked_or_unsafe_source")
            except OSError:
                traversal.gap(path, "source_unreadable")

        def walk(relative: str) -> None:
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
                        detected = parse_ue_descriptor(scoped_reader.resolve_path(path.relative_to(root).as_posix()))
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
                    if target is not None and target != relative:
                        traversal.exclude(directory, "inside_other_package")
                        return
                    item = _build_asset_from_directory(
                        root, directory, relative.split("/"), descriptor, [], "unreal_descriptor", config, warnings,
                    )
                    append(replace(item, handler_id="unreal", applications=("unreal",)))
                    return
                if self.options.hint_for(relative) == "unreal" and not dirs and files and all(
                    Path(entry.name).suffix.casefold() in {".uasset", ".umap", ".uexp", ".ubulk"}
                    for entry in files
                ):
                    # Treat a leaf of Unreal payload files as a package only with a matching header.
                    def has_unreal_header(entry: os.DirEntry) -> bool:
                        if Path(entry.name).suffix.casefold() not in {".uasset", ".umap"}:
                            return False
                        header = scoped_reader.read_header(Path(entry.path).relative_to(root).as_posix(), 4)
                        return header in {b"\xc1\x83\x2a\x9e", b"\x9e\x2a\x83\xc1"}

                    if any(has_unreal_header(entry) for entry in files):
                        if target is not None and target != relative:
                            traversal.exclude(directory, "inside_other_package")
                            return
                        item = _build_asset_from_directory(
                            root, directory, relative.split("/"), None, [], "unreal_payload_hint", config, warnings,
                        )
                        append(replace(item, handler_id="unreal", applications=("unreal",)))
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
            for entry in loose:
                discover_file(entry)
            for child in reversed(dirs):
                child_path = Path(child.path)
                child_relative = child_path.relative_to(root).as_posix()
                if target is not None and not _under(target, child_relative):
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
        coverage = traversal.coverage()
        warnings.extend(f"{gap.reason}: {gap.relative_path or '.'}" for gap in coverage.gaps[:50])
        return DiscoveryResult(tuple(assets), coverage, tuple(warnings[:50]))
