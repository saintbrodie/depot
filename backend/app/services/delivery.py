"""Unified delivery planner, authorizer, and verified staging executor (Phase 3C).

Single source of truth for direct files, Unreal releases, intact archives, directory releases,
virtual sequences, complete multipart archive sets, approved folder subsets, and selected ZIP members.
"""

from __future__ import annotations

import hashlib
import json
import mimetypes
import os
import shutil
import stat
import tempfile
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from typing import Any, BinaryIO
from uuid import uuid4
from zipfile import ZIP_STORED, ZipFile

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.core.path_guard import PathSecurityError, normalize_relative_path
from app.models.asset import Asset, AssetVersion
from app.models.catalog import (
    CatalogGroup,
    CatalogItem,
    CatalogLibraryPolicy,
    CatalogMembership,
    CatalogOccurrence,
    DeliveryManifest,
    DeliveryMember,
)
from app.models.job import DownloadHistory
from app.models.library import Library
from app.models.user import User
from app.services.catalog import get_current_decision, resolve_catalog_item
from app.services.catalog_access import (
    Operation,
    check_download_eligibility,
    intact_container_allowed,
    library_access,
    visible_asset,
)
from app.services.folder_delivery import (
    CHUNK_SIZE,
    BundleError,
    file_revision,
    portable_member_name,
    readonly_source_opener,
    regular_file_revision,
    resolve_folder_plan,
)
from app.services.handlers import library_reader
from app.services.schema import CatalogSchemaError
from app.services.zip_members import inspect_zip

_SCENE_DEPENDENCY_FORMATS = frozenset({"blend", "aep", "aet", "aepx", "prproj", "drp", "c4d", "ma", "mb", "max", "hip", "unity", "uproject", "uplugin", "godot"})
_FREE_SPACE_RESERVE_RATIO = 0.10


class DeliveryError(BundleError):
    """Typed delivery refusal with explicit HTTP status (403, 404, 409, 413, 422, 503)."""


@dataclass(frozen=True, slots=True)
class DeliveryPlanEntry:
    ordinal: int
    occurrence_id: str | None
    source_relative_path: str
    output_name: str
    role: str
    size_bytes: int
    source_revision: str
    stat_revision: tuple[int, ...] | None = None
    zip_member_id: str | None = None


@dataclass(frozen=True, slots=True)
class DeliveryPlan:
    item_id: str
    asset_id: str | None
    library_id: str
    library_root: str
    scope: str
    version_id: str | None
    selection_revision: str
    policy_revision: str
    required_operation: Operation
    output_type: str  # file | zip
    output_filename: str
    member_count: int
    source_bytes_total: int
    entries: tuple[DeliveryPlanEntry, ...]
    eligible: bool = True
    blocker_reason: str | None = None
    blocker_status: int = 200
    boundary_directory: str | None = None
    source_file_path: str | None = None
    release_label: str | None = None
    warnings: tuple[str, ...] = ()
    attribution: dict[str, Any] = field(default_factory=dict)

    def to_dict(self, *, max_entries: int = 100) -> dict[str, Any]:
        return {
            "item_id": self.item_id,
            "asset_id": self.asset_id,
            "scope": self.scope,
            "version_id": self.version_id,
            "release_label": self.release_label,
            "selection_revision": self.selection_revision,
            "policy_revision": self.policy_revision,
            "required_operation": self.required_operation.value,
            "output_type": self.output_type,
            "output_filename": self.output_filename,
            "member_count": self.member_count,
            "source_bytes_total": self.source_bytes_total,
            "eligible": self.eligible,
            "blocker_reason": self.blocker_reason,
            "blocker_status": self.blocker_status if not self.eligible else 200,
            "warnings": list(self.warnings),
            "entries": [
                {
                    "ordinal": e.ordinal,
                    "occurrence_id": e.occurrence_id,
                    "output_name": e.output_name,
                    "role": e.role,
                    "size_bytes": e.size_bytes,
                    "source_revision": e.source_revision,
                }
                for e in self.entries[:max_entries]
            ],
            "entries_truncated": len(self.entries) > max_entries,
        }


@dataclass(slots=True)
class ExecutedDelivery:
    plan: DeliveryPlan
    manifest_id: str
    output_type: str
    output_filename: str
    content_type: str
    size_bytes: int
    member_digests: dict[int, str]
    file_path: Path | None = None
    file_stat_revision: tuple[int, ...] | None = None
    staged_handle: BinaryIO | None = None


def _iso_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _policy_revision_for(db: Session, library_id: str, user_id: str) -> str:
    pol = db.get(CatalogLibraryPolicy, library_id)
    pol_rev = pol.revision if pol else "legacy"
    return hashlib.sha256(f"{library_id}:{user_id}:{pol_rev}".encode("utf-8")).hexdigest()[:24]


def _selection_digest(
    item_id: str,
    scope: str,
    version_id: str | None,
    policy_rev: str,
    entries: list[DeliveryPlanEntry],
) -> str:
    parts = [item_id, scope, version_id or "", policy_rev]
    for e in entries:
        parts.append(f"{e.ordinal}:{e.occurrence_id or ''}:{e.output_name}:{e.source_revision}:{e.size_bytes}")
    return hashlib.sha256("\0".join(parts).encode("utf-8")).hexdigest()[:32]


def _collect_verified_directory_entries(
    source_dir: Path,
    base_rel: str,
    *,
    max_files: int = 20_000,
) -> list[tuple[str, str, tuple[int, ...]]]:
    """Enumerate all regular non-link files under `source_dir` in deterministic order."""
    entries: list[tuple[str, str, tuple[int, ...]]] = []
    seen_portable: set[str] = set()
    root_name = source_dir.name
    stack: list[Path] = [source_dir]
    while stack:
        cur = stack.pop()
        children = sorted(os.scandir(cur), key=lambda d: d.name.casefold())
        subdirs: list[Path] = []
        for entry in children:
            info = entry.stat(follow_symlinks=False)
            if stat.S_ISLNK(info.st_mode) or (
                os.name == "nt" and getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
            ):
                continue
            p = Path(entry.path)
            if stat.S_ISDIR(info.st_mode):
                subdirs.append(p)
            elif stat.S_ISREG(info.st_mode):
                if len(entries) >= max_files:
                    raise DeliveryError("Directory exceeds maximum supported delivery file count", 413)
                sub_rel = p.relative_to(source_dir).as_posix()
                full_rel = f"{base_rel}/{sub_rel}" if base_rel else sub_rel
                out_name = f"{root_name}/{sub_rel}"
                key = portable_member_name(out_name)
                if key in seen_portable:
                    raise DeliveryError("Directory contains conflicting portable filenames", 409)
                seen_portable.add(key)
                entries.append((full_rel, out_name, regular_file_revision(p)))
        for sd in reversed(subdirs):
            stack.append(sd)
    entries.sort(key=lambda item: item[1].casefold())
    return entries


def _check_free_space(cache_dir: Path, estimated_bytes: int) -> None:
    settings = get_settings()
    limit = settings.folder_bundle_max_mib * 1024**2
    if estimated_bytes > limit:
        raise DeliveryError("Delivery exceeds the configured size limit", 413)
    cache_dir.mkdir(parents=True, exist_ok=True)
    usage = shutil.disk_usage(cache_dir)
    reserve = int(usage.total * _FREE_SPACE_RESERVE_RATIO)
    if usage.free - estimated_bytes < reserve:
        raise DeliveryError("Insufficient scratch storage space (10% free-space reserve required)", 503)


def _blocked_plan(
    *,
    item_id: str,
    asset_id: str | None,
    library_id: str,
    library_root: str,
    scope: str,
    version_id: str | None,
    policy_rev: str,
    required_op: Operation,
    reason: str,
    status: int,
    output_filename: str = "unavailable",
    release_label: str | None = None,
) -> DeliveryPlan:
    return DeliveryPlan(
        item_id=item_id,
        asset_id=asset_id,
        library_id=library_id,
        library_root=library_root,
        scope=scope,
        version_id=version_id,
        selection_revision="blocked",
        policy_revision=policy_rev,
        required_operation=required_op,
        output_type="file",
        output_filename=output_filename,
        member_count=0,
        source_bytes_total=0,
        entries=(),
        eligible=False,
        blocker_reason=reason,
        blocker_status=status,
        release_label=release_label,
    )


def plan_item_delivery(
    db: Session,
    item_id: str,
    user: User,
    *,
    scope: str | None = None,
    version_id: str | None = None,
    selected_member_ids: list[str] | None = None,
    occurrence_id: str | None = None,
    token_scopes: frozenset[str] | None = None,
) -> DeliveryPlan:
    """Side-effect-free delivery planner enforcing principal, token, library, occurrence, and boundary rules."""
    item, asset, root_occ = resolve_catalog_item(db, item_id)
    if item is None:
        raise DeliveryError("Item not found", 404)
    library = db.get(Library, item.library_id)
    if library is None:
        raise DeliveryError("Library not found", 404)

    policy_rev = _policy_revision_for(db, library.id, user.id)
    group = db.get(CatalogGroup, item.id)

    # Determine effective scope if caller omitted it
    effective_scope = scope
    if effective_scope is None:
        if selected_member_ids:
            effective_scope = "zip_members"
        elif group is not None and group.group_kind == "sequence" and asset is None:
            effective_scope = "virtual_sequence"
        elif asset is not None:
            ver = (
                db.get(AssetVersion, version_id)
                if version_id
                else (next((v for v in asset.versions if v.is_primary), None) or (asset.versions[0] if asset.versions else None))
            )
            if ver is not None and len(json.loads(ver.part_paths_json or "[]")) > 1:
                effective_scope = "multipart_set"
            elif ver is not None and (ver.ue_version or asset.versions and len(asset.versions) > 1):
                effective_scope = "unreal_version"
            else:
                effective_scope = "direct_file"
        else:
            effective_scope = "virtual_sequence"

    required_op = Operation.EXPORT if effective_scope == "zip_members" else Operation.DOWNLOAD
    if token_scopes is not None and required_op.value not in token_scopes:
        raise DeliveryError(f"Token lacks required '{required_op.value}' scope", 403)

    # ---- Scope 1: Virtual Image Sequence (exact ordered frames -> verified ZIP) ----
    if effective_scope == "virtual_sequence":
        if db.scalar(
            select(Library.id).where(Library.id == library.id, library_access(Library.id, user.id, Operation.DOWNLOAD))
        ) is None:
            raise DeliveryError("Item not available", 404)
        if group is None or group.group_kind != "sequence":
            raise DeliveryError("Item is not a virtual sequence", 422)
        cur_dec = get_current_decision(db, "grouping", f"group:{item.id}")
        if cur_dec is not None and cur_dec.action in ("show_separately", "ignore"):
            return _blocked_plan(
                item_id=item.id, asset_id=None, library_id=library.id, library_root=library.root_path,
                scope="virtual_sequence", version_id=None, policy_rev=policy_rev, required_op=Operation.DOWNLOAD,
                reason="This sequence was split or ignored; download individual frames instead.",
                status=422,
            )
        rows = list(db.execute(
            select(CatalogMembership, CatalogOccurrence)
            .join(CatalogOccurrence, CatalogOccurrence.id == CatalogMembership.occurrence_id)
            .where(CatalogMembership.parent_item_id == item.id)
            .order_by(CatalogMembership.sort_order.asc(), CatalogOccurrence.id.asc())
        ).all())
        active_rows = [(m, o) for m, o in rows if m.state == "active"]
        missing_rows = [(m, o) for m, o in rows if m.state == "missing"]
        if missing_rows or len(active_rows) < 8:
            return _blocked_plan(
                item_id=item.id, asset_id=None, library_id=library.id, library_root=library.root_path,
                scope="virtual_sequence", version_id=None, policy_rev=policy_rev, required_op=Operation.DOWNLOAD,
                reason="Sequence is incomplete or missing frames; refusing partial set delivery.",
                status=422,
            )
        frame_nums = [m.sort_order for m, _ in active_rows]
        if len(set(frame_nums)) != len(frame_nums) or frame_nums != list(range(frame_nums[0], frame_nums[0] + len(frame_nums))):
            return _blocked_plan(
                item_id=item.id, asset_id=None, library_id=library.id, library_root=library.root_path,
                scope="virtual_sequence", version_id=None, policy_rev=policy_rev, required_op=Operation.DOWNLOAD,
                reason="Sequence has non-contiguous or duplicate frame numbers; refusing ambiguous delivery.",
                status=422,
            )
        try:
            reader = library_reader(library.id, library.root_path)
        except (PathSecurityError, CatalogSchemaError) as exc:
            raise DeliveryError("Library storage scope is invalid", 403) from exc

        entries: list[DeliveryPlanEntry] = []
        seen_names: set[str] = set()
        for idx, (mem, occ) in enumerate(active_rows):
            frame_asset = visible_asset(db, occ.container_asset_id, user.id, Operation.DOWNLOAD)
            if frame_asset is None:
                raise DeliveryError("Sequence cannot be delivered because an input is unavailable", 404)
            if frame_asset.availability_status != "available":
                return _blocked_plan(
                    item_id=item.id, asset_id=None, library_id=library.id, library_root=library.root_path,
                    scope="virtual_sequence", version_id=None, policy_rev=policy_rev, required_op=Operation.DOWNLOAD,
                    reason="One or more sequence frames are offline or missing.",
                    status=503 if frame_asset.availability_status == "offline" else 422,
                )
            try:
                fpath = reader.resolve_path(frame_asset.relative_path)
                frev = regular_file_revision(fpath)
            except (PathSecurityError, BundleError) as exc:
                return _blocked_plan(
                    item_id=item.id, asset_id=None, library_id=library.id, library_root=library.root_path,
                    scope="virtual_sequence", version_id=None, policy_rev=policy_rev, required_op=Operation.DOWNLOAD,
                    reason="A sequence frame is unreadable or unsafe.",
                    status=422,
                )
            except OSError:
                return _blocked_plan(
                    item_id=item.id, asset_id=None, library_id=library.id, library_root=library.root_path,
                    scope="virtual_sequence", version_id=None, policy_rev=policy_rev, required_op=Operation.DOWNLOAD,
                    reason="Source storage is offline or a sequence frame is missing.",
                    status=503,
                )
            out_name = PurePosixPath(frame_asset.relative_path).name
            key = portable_member_name(out_name)
            if key in seen_names:
                raise DeliveryError("Sequence contains conflicting frame names", 409)
            seen_names.add(key)
            entries.append(DeliveryPlanEntry(
                ordinal=idx,
                occurrence_id=occ.id,
                source_relative_path=frame_asset.relative_path,
                output_name=out_name,
                role="frame",
                size_bytes=frev[2],
                source_revision=f"{frev[0]}:{frev[1]}:{frev[2]}:{frev[3]}",
                stat_revision=frev,
            ))
        seq_slug = PurePosixPath(group.boundary_key).stem.replace("#", "").strip(" _.-") or "sequence"
        out_zip = f"{seq_slug}-{len(entries)}frames.zip"
        sel_rev = _selection_digest(item.id, "virtual_sequence", None, policy_rev, entries)
        return DeliveryPlan(
            item_id=item.id,
            asset_id=None,
            library_id=library.id,
            library_root=library.root_path,
            scope="virtual_sequence",
            version_id=None,
            selection_revision=sel_rev,
            policy_revision=policy_rev,
            required_operation=Operation.DOWNLOAD,
            output_type="zip",
            output_filename=out_zip,
            member_count=len(entries),
            source_bytes_total=sum(e.size_bytes for e in entries),
            entries=tuple(entries),
            release_label=f"Verified sequence ({len(entries)} frames)",
        )

    # All remaining scopes target a physical Asset
    if asset is None:
        raise DeliveryError("Selected scope requires a physical asset", 422)

    # ---- Scope 2: Approved folder subset ----
    if effective_scope == "approved_subset":
        folder_plan = resolve_folder_plan(db, asset.id, user.id)
        reader = folder_plan.reader()
        entries = []
        for idx, member in enumerate(folder_plan.members):
            try:
                fpath = reader.resolve_path(member.path)
                frev = regular_file_revision(fpath)
            except (PathSecurityError, BundleError) as exc:
                raise DeliveryError(str(exc), 409) from exc
            except OSError as exc:
                raise DeliveryError("Approved bundle input is offline or missing", 503) from exc
            mem_asset = db.scalar(select(Asset).where(Asset.library_id == library.id, Asset.relative_path == member.path))
            mem_occ = (
                db.scalar(
                    select(CatalogOccurrence).where(
                        CatalogOccurrence.container_asset_id == mem_asset.id, CatalogOccurrence.member_key == ""
                    )
                )
                if mem_asset
                else None
            )
            entries.append(DeliveryPlanEntry(
                ordinal=idx,
                occurrence_id=mem_occ.id if mem_occ else None,
                source_relative_path=member.path,
                output_name=member.name,
                role=member.role,
                size_bytes=frev[2],
                source_revision=f"{folder_plan.revision}:{frev[0]}:{frev[1]}:{frev[2]}:{frev[3]}",
                stat_revision=frev,
            ))
        sel_rev = _selection_digest(item.id, "approved_subset", folder_plan.revision, policy_rev, entries)
        return DeliveryPlan(
            item_id=item.id,
            asset_id=asset.id,
            library_id=library.id,
            library_root=library.root_path,
            scope="approved_subset",
            version_id=None,
            selection_revision=sel_rev,
            policy_revision=policy_rev,
            required_operation=Operation.DOWNLOAD,
            output_type="zip",
            output_filename=f"{Path(folder_plan.directory).name}-components.zip",
            member_count=len(entries),
            source_bytes_total=sum(e.size_bytes for e in entries),
            entries=tuple(entries),
            release_label=f"Approved subset ({len(entries)} files)",
        )

    # ---- Scope 3: Selected ZIP member export ----
    if effective_scope == "zip_members":
        if visible_asset(db, asset.id, user.id, Operation.EXPORT) is None:
            raise DeliveryError("ZIP member export requires explicit export permission and known license rights", 403)
        if not selected_member_ids:
            raise DeliveryError("Select at least one ZIP member to export", 422)
        if root_occ is None or root_occ.license_status != "known":
            raise DeliveryError("ZIP member export requires known license rights", 403)
        try:
            reader = library_reader(library.id, library.root_path)
            zpath = reader.resolve_path(asset.relative_path)
            zrev = regular_file_revision(zpath)
            with open(zpath, "rb", opener=readonly_source_opener) as handle:
                all_members = inspect_zip(handle, asset.id)
        except (PathSecurityError, CatalogSchemaError) as exc:
            raise DeliveryError("ZIP source path is outside allowed scope", 403) from exc
        except BundleError as exc:
            raise DeliveryError(str(exc), exc.status) from exc
        except OSError as exc:
            raise DeliveryError("ZIP archive is offline or unreadable", 503) from exc

        by_id = {m.id: m for m in all_members}
        entries = []
        for idx, mid in enumerate(dict.fromkeys(selected_member_ids)):
            member = by_id.get(mid)
            if member is None:
                raise DeliveryError("One or more requested ZIP members are unavailable", 404)
            entries.append(DeliveryPlanEntry(
                ordinal=idx,
                occurrence_id=member.id,
                source_relative_path=asset.relative_path,
                output_name=member.name,
                role="zip_member",
                size_bytes=member.size,
                source_revision=f"{zrev[2]}:{zrev[3]}:{member.crc}:{member.size}",
                stat_revision=zrev,
                zip_member_id=member.id,
            ))
        sel_rev = _selection_digest(item.id, "zip_members", None, policy_rev, entries)
        return DeliveryPlan(
            item_id=item.id,
            asset_id=asset.id,
            library_id=library.id,
            library_root=library.root_path,
            scope="zip_members",
            version_id=None,
            selection_revision=sel_rev,
            policy_revision=policy_rev,
            required_operation=Operation.EXPORT,
            output_type="zip",
            output_filename=f"{Path(asset.relative_path).stem}-selected.zip",
            member_count=len(entries),
            source_bytes_total=sum(e.size_bytes for e in entries),
            entries=tuple(entries),
            release_label=f"Selected ZIP members ({len(entries)} files)",
        )

    # ---- Scopes 4-6: Physical asset download (direct_file, unreal_version, intact_archive, directory_release, multipart_set) ----
    if visible_asset(db, asset.id, user.id, Operation.DOWNLOAD) is None:
        raise DeliveryError("Asset is not available for download", 404)

    version: AssetVersion | None = None
    if version_id:
        version = db.get(AssetVersion, version_id)
        if version is None or version.asset_id != asset.id:
            raise DeliveryError("Asset version not found", 404)
    else:
        version = next((v for v in asset.versions if v.is_primary), None) or (
            asset.versions[0] if asset.versions else None
        )

    # Check if multipart set
    part_paths: list[str] = []
    if version is not None:
        try:
            parsed_parts = json.loads(version.part_paths_json or "[]")
            if isinstance(parsed_parts, list):
                part_paths = [str(p) for p in parsed_parts if isinstance(p, str) and p]
        except (TypeError, ValueError):
            part_paths = []

    if effective_scope == "multipart_set" or (len(part_paths) > 1 and effective_scope in ("multipart_set", "unreal_version", "intact_archive")):
        if not intact_container_allowed(db, asset.id, Operation.DOWNLOAD):
            raise DeliveryError("Multipart archive is restricted", 404)
        if len(part_paths) < 2:
            return _blocked_plan(
                item_id=item.id, asset_id=asset.id, library_id=library.id, library_root=library.root_path,
                scope="multipart_set", version_id=version.id if version else None, policy_rev=policy_rev,
                required_op=Operation.DOWNLOAD,
                reason="Multipart archive set is incomplete.",
                status=422,
                release_label=version.label if version else None,
            )
        try:
            reader = library_reader(library.id, library.root_path)
        except (PathSecurityError, CatalogSchemaError) as exc:
            raise DeliveryError("Library storage scope is invalid", 403) from exc

        entries = []
        seen_names = set()
        for idx, part_rel in enumerate(part_paths):
            try:
                ppath = reader.resolve_path(part_rel)
                prev = regular_file_revision(ppath)
            except (PathSecurityError, BundleError):
                return _blocked_plan(
                    item_id=item.id, asset_id=asset.id, library_id=library.id, library_root=library.root_path,
                    scope="multipart_set", version_id=version.id if version else None, policy_rev=policy_rev,
                    required_op=Operation.DOWNLOAD,
                    reason="A required archive part is missing, unreadable, or unsafe; refusing partial delivery.",
                    status=422,
                    release_label=version.label if version else None,
                )
            except OSError:
                return _blocked_plan(
                    item_id=item.id, asset_id=asset.id, library_id=library.id, library_root=library.root_path,
                    scope="multipart_set", version_id=version.id if version else None, policy_rev=policy_rev,
                    required_op=Operation.DOWNLOAD,
                    reason="A required archive part is missing on storage; refusing incomplete multipart delivery.",
                    status=422,
                    release_label=version.label if version else None,
                )
            out_name = PurePosixPath(part_rel).name
            key = portable_member_name(out_name)
            if key in seen_names:
                raise DeliveryError("Multipart archive has conflicting part names", 409)
            seen_names.add(key)
            entries.append(DeliveryPlanEntry(
                ordinal=idx,
                occurrence_id=root_occ.id if root_occ else None,
                source_relative_path=part_rel,
                output_name=out_name,
                role="archive_part",
                size_bytes=prev[2],
                source_revision=f"{prev[0]}:{prev[1]}:{prev[2]}:{prev[3]}",
                stat_revision=prev,
            ))
        base_stem = Path(part_paths[0]).name.split(".")[0] or asset.slug or "archive"
        out_zip = f"{base_stem}-all-{len(entries)}-parts.zip"
        sel_rev = _selection_digest(item.id, "multipart_set", version.id if version else None, policy_rev, entries)
        return DeliveryPlan(
            item_id=item.id,
            asset_id=asset.id,
            library_id=library.id,
            library_root=library.root_path,
            scope="multipart_set",
            version_id=version.id if version else None,
            selection_revision=sel_rev,
            policy_revision=policy_rev,
            required_operation=Operation.DOWNLOAD,
            output_type="zip",
            output_filename=out_zip,
            member_count=len(entries),
            source_bytes_total=sum(e.size_bytes for e in entries),
            entries=tuple(entries),
            release_label=f"Complete multipart archive ({len(entries)} parts — packaged unmodified, not extracted)",
            warnings=("All multipart archive files are packaged unmodified into one ZIP without extracting inner contents.",),
        )

    # Standard single-file or directory release check via check_download_eligibility
    eligible, blocked_reason, blocked_status = check_download_eligibility(db, asset, version)
    if not eligible:
        return _blocked_plan(
            item_id=item.id, asset_id=asset.id, library_id=library.id, library_root=library.root_path,
            scope=effective_scope, version_id=version.id if version else None, policy_rev=policy_rev,
            required_op=Operation.DOWNLOAD,
            reason=blocked_reason or "Download unavailable",
            status=blocked_status,
            release_label=version.label if version else None,
        )

    rel_path = version.relative_path if version else asset.relative_path
    try:
        reader = library_reader(library.id, library.root_path)
        source_path = reader.resolve_path(rel_path)
        info = source_path.lstat()
    except (PathSecurityError, CatalogSchemaError) as exc:
        raise DeliveryError("Source path is outside the read-only library scope", 403) from exc
    except OSError as exc:
        return _blocked_plan(
            item_id=item.id, asset_id=asset.id, library_id=library.id, library_root=library.root_path,
            scope=effective_scope, version_id=version.id if version else None, policy_rev=policy_rev,
            required_op=Operation.DOWNLOAD,
            reason="Source asset is currently offline or missing on storage.",
            status=503,
            release_label=version.label if version else None,
        )

    if stat.S_ISDIR(info.st_mode):
        try:
            dir_entries = _collect_verified_directory_entries(source_path, rel_path)
        except OSError as exc:
            return _blocked_plan(
                item_id=item.id, asset_id=asset.id, library_id=library.id, library_root=library.root_path,
                scope="directory_release", version_id=version.id if version else None, policy_rev=policy_rev,
                required_op=Operation.DOWNLOAD,
                reason="Source directory could not be completely read.",
                status=503,
                release_label=version.label if version else None,
            )
        if not dir_entries:
            return _blocked_plan(
                item_id=item.id, asset_id=asset.id, library_id=library.id, library_root=library.root_path,
                scope="directory_release", version_id=version.id if version else None, policy_rev=policy_rev,
                required_op=Operation.DOWNLOAD,
                reason="Directory contains no deliverable regular files.",
                status=422,
                release_label=version.label if version else None,
            )
        entries = [
            DeliveryPlanEntry(
                ordinal=idx,
                occurrence_id=root_occ.id if root_occ else None,
                source_relative_path=full_rel,
                output_name=out_name,
                role="payload",
                size_bytes=frev[2],
                source_revision=f"{frev[0]}:{frev[1]}:{frev[2]}:{frev[3]}",
                stat_revision=frev,
            )
            for idx, (full_rel, out_name, frev) in enumerate(dir_entries)
        ]
        actual_scope = "unreal_version" if (version and version.ue_version) else "directory_release"
        sel_rev = _selection_digest(item.id, actual_scope, version.id if version else None, policy_rev, entries)
        return DeliveryPlan(
            item_id=item.id,
            asset_id=asset.id,
            library_id=library.id,
            library_root=library.root_path,
            scope=actual_scope,
            version_id=version.id if version else None,
            selection_revision=sel_rev,
            policy_revision=policy_rev,
            required_operation=Operation.DOWNLOAD,
            output_type="zip",
            output_filename=f"{source_path.name}.zip",
            member_count=len(entries),
            source_bytes_total=sum(e.size_bytes for e in entries),
            entries=tuple(entries),
            boundary_directory=rel_path,
            release_label=f"Selected local release: {version.label}" if version else f"Local folder ({len(entries)} files)",
        )

    if stat.S_ISREG(info.st_mode):
        try:
            frev = regular_file_revision(source_path)
        except BundleError as exc:
            raise DeliveryError(str(exc), exc.status) from exc
        entry = DeliveryPlanEntry(
            ordinal=0,
            occurrence_id=root_occ.id if root_occ else None,
            source_relative_path=rel_path,
            output_name=source_path.name,
            role="payload",
            size_bytes=frev[2],
            source_revision=f"{frev[0]}:{frev[1]}:{frev[2]}:{frev[3]}",
            stat_revision=frev,
        )
        actual_scope = "unreal_version" if (version and version.ue_version) else "direct_file"
        sel_rev = _selection_digest(item.id, actual_scope, version.id if version else None, policy_rev, [entry])
        warnings: tuple[str, ...] = ()
        if (asset.package_format or "").casefold() in _SCENE_DEPENDENCY_FORMATS:
            warnings = ("Downloading this single file delivers only this occurrence; companion textures or dependencies are not bundled.",)
        return DeliveryPlan(
            item_id=item.id,
            asset_id=asset.id,
            library_id=library.id,
            library_root=library.root_path,
            scope=actual_scope,
            version_id=version.id if version else None,
            selection_revision=sel_rev,
            policy_revision=policy_rev,
            required_operation=Operation.DOWNLOAD,
            output_type="file",
            output_filename=source_path.name,
            member_count=1,
            source_bytes_total=frev[2],
            entries=(entry,),
            source_file_path=str(source_path),
            release_label=f"Selected local release: {version.label}" if version else source_path.name,
            warnings=warnings,
        )

    raise DeliveryError("Source is not a regular file or directory", 403)


def execute_delivery_plan(
    db: Session,
    item_id: str,
    user: User,
    *,
    scope: str | None = None,
    version_id: str | None = None,
    selected_member_ids: list[str] | None = None,
    expected_selection_revision: str | None = None,
    token_scopes: frozenset[str] | None = None,
    token_id: str | None = None,
    ip_address: str | None = None,
    cancelled: Callable[[], bool] = lambda: False,
) -> ExecutedDelivery:
    """Validate, stage, hash, re-verify, and record an authoritative delivery snapshot."""
    plan = plan_item_delivery(
        db,
        item_id,
        user,
        scope=scope,
        version_id=version_id,
        selected_member_ids=selected_member_ids,
        token_scopes=token_scopes,
    )
    if not plan.eligible:
        raise DeliveryError(plan.blocker_reason or "Delivery is blocked", plan.blocker_status)
    if expected_selection_revision and plan.selection_revision != expected_selection_revision:
        raise DeliveryError(
            "Selection or source contents changed since planning; refresh contents to get a new plan.",
            409,
        )

    manifest_id = str(uuid4())
    now_iso = _iso_now()
    manifest = DeliveryManifest(
        id=manifest_id,
        item_id=plan.item_id,
        requester_user_id=user.id,
        token_id=token_id,
        scope=plan.scope,
        version_id=plan.version_id,
        selection_revision=plan.selection_revision,
        policy_revision=plan.policy_revision,
        output_type=plan.output_type,
        output_filename=plan.output_filename,
        member_count=plan.member_count,
        source_bytes_total=plan.source_bytes_total,
        status="planned",
        attribution_json=json.dumps(plan.attribution),
        created_at=now_iso,
    )
    db.add(manifest)
    db.flush()

    settings = get_settings()
    content_type = mimetypes.guess_type(plan.output_filename)[0] or (
        "application/zip" if plan.output_type == "zip" else "application/octet-stream"
    )

    if plan.output_type == "file":
        entry = plan.entries[0]
        assert plan.source_file_path is not None
        fpath = Path(plan.source_file_path)
        try:
            before_rev = regular_file_revision(fpath)
            if entry.stat_revision is not None and before_rev != entry.stat_revision:
                raise DeliveryError("Source file changed before delivery", 409)
        except OSError as exc:
            manifest.status = "failed"
            manifest.blocker_reason = "Source file unavailable"
            db.commit()
            raise DeliveryError("Source file is offline or missing", 503) from exc

        db.add(DeliveryMember(
            manifest_id=manifest_id,
            ordinal=0,
            occurrence_id=entry.occurrence_id,
            source_relative_path=entry.source_relative_path,
            output_name=entry.output_name,
            role=entry.role,
            source_revision=entry.source_revision,
            size_bytes=before_rev[2],
            sha256=None,
        ))
        manifest.output_bytes_total = before_rev[2]
        manifest.status = "completed"
        manifest.completed_at = _iso_now()
        db.add(DownloadHistory(
            asset_id=plan.asset_id,
            item_id=plan.item_id,
            manifest_id=manifest_id,
            version_id=plan.version_id,
            user_id=user.id,
            filename=plan.output_filename,
            bytes_sent=before_rev[2],
            delivery_mode="direct",
            completion_status="completed",
            ip_address=ip_address,
        ))
        if plan.asset_id:
            asset_row = db.get(Asset, plan.asset_id)
            if asset_row is not None:
                asset_row.download_count = (asset_row.download_count or 0) + 1
        db.commit()
        return ExecutedDelivery(
            plan=plan,
            manifest_id=manifest_id,
            output_type="file",
            output_filename=plan.output_filename,
            content_type=content_type,
            size_bytes=before_rev[2],
            member_digests={},
            file_path=fpath,
            file_stat_revision=before_rev,
        )

    # Staged ZIP execution (directory_release, virtual_sequence, multipart_set, approved_subset, zip_members)
    cache_dir = settings.archive_cache_dir
    if cache_dir.resolve() != settings.data_path.resolve() / cache_dir.name:
        raise DeliveryError("Delivery scratch storage is unavailable", 503)
    estimated = plan.source_bytes_total + len(plan.entries) * 2304
    _check_free_space(cache_dir, estimated)

    reader = library_reader(plan.library_id, plan.library_root)
    deadline = time.monotonic() + settings.folder_bundle_timeout_seconds
    output: BinaryIO | None = None
    digests: dict[int, str] = {}

    try:
        output = tempfile.TemporaryFile(mode="w+b", dir=cache_dir)
        if plan.scope == "zip_members":
            # Extract selected ZIP members safely into a fresh verified ZIP
            zpath = reader.resolve_path(plan.entries[0].source_relative_path)
            expected_zrev = plan.entries[0].stat_revision
            with open(zpath, "rb", opener=readonly_source_opener) as src_file:
                if expected_zrev and file_revision(os.fstat(src_file.fileno())) != expected_zrev:
                    raise DeliveryError("Source ZIP archive changed during export", 409)
                with ZipFile(src_file, "r") as src_zip, ZipFile(output, "w", compression=ZIP_STORED) as dst_zip:
                    for entry in plan.entries:
                        if cancelled():
                            raise DeliveryError("Delivery cancelled", 409)
                        if time.monotonic() > deadline:
                            raise DeliveryError("Delivery exceeded its processing time limit", 503)
                        hasher = hashlib.sha256()
                        with src_zip.open(entry.output_name, "r") as member_in, dst_zip.open(entry.output_name, "w") as member_out:
                            written = 0
                            while True:
                                if cancelled():
                                    raise DeliveryError("Delivery cancelled", 409)
                                chunk = member_in.read(CHUNK_SIZE)
                                if not chunk:
                                    break
                                hasher.update(chunk)
                                member_out.write(chunk)
                                written += len(chunk)
                                if written > settings.folder_bundle_max_mib * 1024**2:
                                    raise DeliveryError("Export exceeds configured size limit", 413)
                        digests[entry.ordinal] = hasher.hexdigest()
                if expected_zrev and file_revision(os.fstat(src_file.fileno())) != expected_zrev:
                    raise DeliveryError("Source ZIP archive changed during export", 409)
        else:
            with ZipFile(output, "w", compression=ZIP_STORED) as archive:
                for entry in plan.entries:
                    if cancelled():
                        raise DeliveryError("Delivery cancelled", 409)
                    if time.monotonic() > deadline:
                        raise DeliveryError("Delivery exceeded its processing time limit", 503)
                    src_path = reader.resolve_path(entry.source_relative_path)
                    expected = entry.stat_revision or regular_file_revision(src_path)
                    hasher = hashlib.sha256()
                    with open(src_path, "rb", opener=readonly_source_opener) as src_f, archive.open(entry.output_name, "w") as dst_e:
                        if file_revision(os.fstat(src_f.fileno())) != expected:
                            raise DeliveryError("A required delivery input changed during staging", 409)
                        remaining = expected[2]
                        while remaining > 0:
                            if cancelled():
                                raise DeliveryError("Delivery cancelled", 409)
                            if time.monotonic() > deadline:
                                raise DeliveryError("Delivery exceeded its processing time limit", 503)
                            chunk = src_f.read(min(remaining, CHUNK_SIZE))
                            if not chunk:
                                raise DeliveryError("A required delivery input truncated during staging", 409)
                            hasher.update(chunk)
                            dst_e.write(chunk)
                            remaining -= len(chunk)
                        if src_f.read(1):
                            raise DeliveryError("A required delivery input grew during staging", 409)
                        if file_revision(os.fstat(src_f.fileno())) != expected:
                            raise DeliveryError("A required delivery input changed during staging", 409)
                    digests[entry.ordinal] = hasher.hexdigest()

            # Post-staging re-verification: re-stat every input & re-enumerate directory boundary if applicable
            for entry in plan.entries:
                src_path = reader.resolve_path(entry.source_relative_path)
                expected = entry.stat_revision
                if expected is not None and regular_file_revision(src_path) != expected:
                    raise DeliveryError("A required delivery input changed before publication", 409)
            if plan.boundary_directory is not None:
                bdir = reader.resolve_path(plan.boundary_directory)
                after_entries = _collect_verified_directory_entries(bdir, plan.boundary_directory)
                before_sig = [(e.output_name, e.stat_revision) for e in plan.entries]
                after_sig = [(out_name, rev) for _, out_name, rev in after_entries]
                if after_sig != before_sig:
                    raise DeliveryError("Directory contents changed during staging; refresh and retry", 409)

        output_size = output.tell()
        if output_size > settings.folder_bundle_max_mib * 1024**2:
            raise DeliveryError("Staged archive exceeds configured size limit", 413)

        # Re-check live authorization & policy revision before publishing!
        rechecked = plan_item_delivery(
            db,
            item_id,
            user,
            scope=scope,
            version_id=version_id,
            selected_member_ids=selected_member_ids,
            token_scopes=token_scopes,
        )
        if not rechecked.eligible or rechecked.selection_revision != plan.selection_revision or rechecked.policy_revision != plan.policy_revision:
            raise DeliveryError("Permissions or selection changed during staging", 409)

        # Persist immutable member digests & manifest digest
        manifest_hasher = hashlib.sha256()
        for entry in plan.entries:
            sha = digests.get(entry.ordinal, "")
            manifest_hasher.update(f"{entry.ordinal}:{entry.output_name}:{sha}\n".encode("utf-8"))
            db.add(DeliveryMember(
                manifest_id=manifest_id,
                ordinal=entry.ordinal,
                occurrence_id=entry.occurrence_id,
                source_relative_path=entry.source_relative_path,
                output_name=entry.output_name,
                role=entry.role,
                source_revision=entry.source_revision,
                size_bytes=entry.size_bytes,
                sha256=sha or None,
            ))
        manifest.output_bytes_total = output_size
        manifest.manifest_digest = manifest_hasher.hexdigest()
        manifest.status = "completed"
        manifest.completed_at = _iso_now()
        db.add(DownloadHistory(
            asset_id=plan.asset_id,
            item_id=plan.item_id,
            manifest_id=manifest_id,
            version_id=plan.version_id,
            user_id=user.id,
            filename=plan.output_filename,
            bytes_sent=output_size,
            delivery_mode="zip_staged",
            completion_status="completed",
            ip_address=ip_address,
        ))
        if plan.asset_id:
            asset_row = db.get(Asset, plan.asset_id)
            if asset_row is not None:
                asset_row.download_count = (asset_row.download_count or 0) + 1
        db.commit()

        output.seek(0)
        return ExecutedDelivery(
            plan=plan,
            manifest_id=manifest_id,
            output_type="zip",
            output_filename=plan.output_filename,
            content_type="application/zip",
            size_bytes=output_size,
            member_digests=digests,
            staged_handle=output,
        )
    except DeliveryError as exc:
        if output is not None:
            output.close()
        manifest.status = "cancelled" if exc.status == 409 and "cancelled" in str(exc).lower() else "failed"
        manifest.blocker_reason = str(exc)[:500]
        db.commit()
        raise
    except (OSError, PathSecurityError, CatalogSchemaError) as exc:
        if output is not None:
            output.close()
        manifest.status = "failed"
        manifest.blocker_reason = str(exc)[:500]
        db.commit()
        raise DeliveryError("A required delivery input or scratch storage is unavailable", 503) from exc
    except BaseException:
        if output is not None:
            output.close()
        raise
