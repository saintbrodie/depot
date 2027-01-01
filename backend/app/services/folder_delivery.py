"""Plan and stage exact bundles of approved, unchanged source files."""

from __future__ import annotations

import json
import os
import stat
import tempfile
import time
import unicodedata
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import BinaryIO
from uuid import uuid4
from zipfile import ZIP_STORED, ZipFile

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.core.path_guard import PathSecurityError, normalize_relative_path
from app.models.asset import Asset
from app.models.catalog import CatalogOccurrence, CatalogRelationship, FolderDeliveryManifest
from app.models.library import Library
from app.services.catalog_access import Operation, relationship_access, visible_asset
from app.services.handler_contracts import ReadOnlyLibrary
from app.services.handlers import library_reader
from app.services.schema import CatalogSchemaError

MAX_MEMBERS = 64
CHUNK_SIZE = 1024 * 1024
ROLES = {"delivery_payload", "delivery_attribution"}
WINDOWS_DEVICES = {"con", "prn", "aux", "nul", "conin$", "conout$"} | {
    f"{prefix}{suffix}" for prefix in ("com", "lpt") for suffix in "123456789¹²³"
}


class BundleError(ValueError):
    def __init__(self, message: str, status: int = 409):
        super().__init__(message)
        self.status = status


@dataclass(frozen=True, slots=True)
class Member:
    path: str
    name: str
    role: str
    rights: tuple


@dataclass(frozen=True, slots=True)
class FolderPlan:
    revision: str
    library_id: str
    root: str
    directory: str
    members: tuple[Member, ...]
    policy: str | None = None

    def reader(self) -> ReadOnlyLibrary:
        return library_reader(self.library_id, self.root, self.directory, policy=self.policy)


def portable_member_name(name: str) -> str:
    """Return a portable collision key for a canonical ZIP file name."""
    if not name or len(name.encode("utf-8")) > 1024 or len(name.split("/")) > 24:
        raise BundleError("Unsupported bundle member name")
    if normalize_relative_path(name) != name:
        raise BundleError("Unsupported bundle member name")
    for part in name.split("/"):
        if (
            part.rstrip(". ") != part
            or part.partition(".")[0].rstrip().casefold() in WINDOWS_DEVICES
            or any(ord(char) < 32 or char in '<>:"\\|?*' for char in part)
        ):
            raise BundleError("Unsupported bundle member name")
    return unicodedata.normalize("NFC", name).casefold()


def _member_name(directory: str, path: str) -> str:
    try:
        relative = PurePosixPath(path).relative_to(directory).as_posix()
        if relative == ".":
            raise ValueError
        portable_member_name(relative)
    except (PathSecurityError, ValueError) as exc:
        raise BundleError("Bundle requires regular files within its folder", 422) from exc
    return relative


def approve_folder_manifest(
    db: Session, asset: Asset, user_id: str, selected: dict[str, str],
) -> FolderDeliveryManifest:
    """Register only deliberately approved source occurrences. Caller commits and audits."""
    library = db.get(Library, asset.library_id)
    reader = library_reader(library.id, library.root_path, asset.relative_path, policy=library.discovery_config_json)
    if not reader.resolve_path(asset.relative_path).is_dir():
        raise BundleError("Bundle parent must be a cataloged folder", 422)
    revision = str(uuid4())
    relationships = []
    for member_id, role in selected.items():
        member = visible_asset(db, member_id, user_id)
        occurrence = db.get(CatalogOccurrence, member_id)
        if member is None or occurrence is None or member.library_id != asset.library_id:
            raise BundleError("Required bundle member is unavailable", 404)
        _member_name(asset.relative_path, member.relative_path)
        if not stat.S_ISREG(reader.resolve_path(member.relative_path).lstat().st_mode):
            raise BundleError("Bundle requires regular files within its folder", 422)
        relationships.append(CatalogRelationship(
            id=str(uuid4()), parent_id=asset.id, occurrence_id=occurrence.id,
            role=role, method="manual_delivery", evidence="Explicit folder bundle approval",
            evidence_revision=revision, confidence=1, decision="accepted", reviewed_by=user_id,
        ))
    manifest = db.get(FolderDeliveryManifest, asset.id)
    if manifest is None:
        manifest = FolderDeliveryManifest(asset_id=asset.id)
        db.add(manifest)
    else:
        previous = db.scalars(select(CatalogRelationship).where(
            CatalogRelationship.id.in_(json.loads(manifest.relationship_ids_json)),
        ))
        for relationship in previous:
            relationship.decision = "rejected"
    db.add_all(relationships)
    manifest.revision = revision
    manifest.relationship_ids_json = json.dumps([relationship.id for relationship in relationships])
    return manifest


def resolve_folder_plan(db: Session, asset_id: str, user_id: str) -> FolderPlan:
    manifest = db.get(FolderDeliveryManifest, asset_id)
    asset = visible_asset(db, asset_id, user_id, Operation.DOWNLOAD)
    if manifest is None or asset is None:
        raise BundleError("Bundle not available", 404)
    library = db.get(Library, asset.library_id)
    members = []
    portable_names = set()
    for relationship_id in json.loads(manifest.relationship_ids_json):
        if not relationship_access(db, relationship_id, user_id, Operation.DOWNLOAD):
            raise BundleError("Bundle not available", 404)
        relationship = db.get(CatalogRelationship, relationship_id)
        occurrence = db.get(CatalogOccurrence, relationship.occurrence_id)
        member = db.get(Asset, occurrence.container_asset_id)
        if (
            relationship.parent_id != asset.id or relationship.role not in ROLES
            or relationship.evidence_revision != manifest.revision or occurrence.member_key != ""
            or member.library_id != library.id
        ):
            raise BundleError("Bundle not available", 404)
        name = _member_name(asset.relative_path, member.relative_path)
        key = portable_member_name(name)
        if key in portable_names:
            raise BundleError("Bundle has conflicting member names")
        portable_names.add(key)
        rights = (
            relationship.id, relationship.allowed_operations_json, occurrence.source_revision,
            occurrence.owner, occurrence.license_reference, occurrence.license_status,
            occurrence.policy_revision, occurrence.allowed_operations_json, occurrence.provenance_json,
        )
        members.append(Member(member.relative_path, name, relationship.role, rights))
    if not any(member.role == "delivery_payload" for member in members) or len(members) > MAX_MEMBERS:
        raise BundleError("Bundle not available", 404)
    for key in portable_names:
        if any("/".join(key.split("/")[:depth]) in portable_names for depth in range(1, key.count("/") + 1)):
            raise BundleError("Bundle has conflicting file and directory names")
    return FolderPlan(manifest.revision, library.id, library.root_path, asset.relative_path, tuple(members),
                      library.discovery_config_json)


def file_revision(info: os.stat_result) -> tuple[int, ...]:
    fields = (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns)
    # Windows reports different ctime semantics for path and descriptor queries.
    return fields if os.name == "nt" else (*fields, info.st_ctime_ns)


def regular_file_revision(path: Path) -> tuple[int, ...]:
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        raise BundleError("A required bundle file is unavailable")
    return file_revision(info)


def readonly_source_opener(path, flags):
    return os.open(path, flags | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))


def stage_folder_bundle(plan: FolderPlan) -> BinaryIO:
    """Stage a complete result before sending headers. Caller owns the returned handle."""
    settings = get_settings()
    cache = settings.archive_cache_dir
    if cache.resolve() != settings.data_path.resolve() / cache.name:
        raise BundleError("Bundle scratch storage is unavailable", 503)
    output = None
    deadline = time.monotonic() + settings.folder_bundle_timeout_seconds
    try:
        reader = plan.reader()
        sources = [
            (member, regular_file_revision(reader.resolve_path(member.path))) for member in plan.members
        ]
        limit = settings.folder_bundle_max_mib * 1024**2
        # Reserve space for the ZIP records and names as well as unchanged file bytes.
        if sum(revision[2] for _, revision in sources) + len(sources) * 2304 > limit:
            raise BundleError("Bundle exceeds the configured size limit", 413)
        cache.mkdir(exist_ok=True, parents=True)
        output = tempfile.TemporaryFile(mode="w+b", dir=cache)
        with ZipFile(output, "w", compression=ZIP_STORED) as archive:
            for member, expected in sources:
                if time.monotonic() > deadline:
                    raise BundleError("Bundle exceeded its processing time limit", 503)
                source = reader.resolve_path(member.path)
                with open(source, "rb", opener=readonly_source_opener) as contents, archive.open(member.name, "w") as entry:
                    if file_revision(os.fstat(contents.fileno())) != expected:
                        raise BundleError("A required bundle file changed during delivery")
                    remaining = expected[2]
                    while remaining:
                        if time.monotonic() > deadline:
                            raise BundleError("Bundle exceeded its processing time limit", 503)
                        chunk = contents.read(min(remaining, CHUNK_SIZE))
                        if not chunk:
                            raise BundleError("A required bundle file changed during delivery")
                        entry.write(chunk)
                        remaining -= len(chunk)
                    if file_revision(os.fstat(contents.fileno())) != expected:
                        raise BundleError("A required bundle file changed during delivery")
        for member, expected in sources:
            if regular_file_revision(reader.resolve_path(member.path)) != expected:
                raise BundleError("A required bundle file changed during delivery")
        if output.tell() > limit:
            raise BundleError("Bundle exceeds the configured size limit", 413)
        output.seek(0)
        return output
    except (OSError, PathSecurityError, CatalogSchemaError) as exc:
        if output is not None:
            output.close()
        raise BundleError("A required bundle input or scratch storage is unavailable", 503) from exc
    except BaseException:
        if output is not None:
            output.close()
        raise
