"""Bounded, read-only inspection and selected delivery for ordinary ZIP files."""

from __future__ import annotations

import os
import struct
import time
import zlib
from collections.abc import Callable
from dataclasses import dataclass
from typing import BinaryIO
from uuid import NAMESPACE_URL, uuid5
from zipfile import BadZipFile, ZIP_DEFLATED, ZIP_STORED, ZipFile, ZipInfo

from app.config import get_settings
from app.core.path_guard import PathSecurityError
from app.services.folder_delivery import BundleError, CHUNK_SIZE, portable_member_name

_END = struct.Struct("<4s4H2LH")
_MAX_COMMENT = 65535
_MAX_DIRECTORY_BYTES = 4 * 1024**2
_MAX_RATIO = 250
_MAX_ENTRIES = 4096


@dataclass(frozen=True, slots=True)
class ZipMember:
    id: str
    name: str
    size: int
    crc: int


def _declared_count(source: BinaryIO) -> int:
    """Bound the bytes allocated by ZipFile before it reads the central directory."""
    size = os.fstat(source.fileno()).st_size
    source.seek(max(0, size - _MAX_COMMENT - _END.size))
    offset = source.tell()
    tail = source.read(_MAX_COMMENT + _END.size)
    end = tail.rfind(b"PK\x05\x06")
    if end < 0 or end + _END.size > len(tail):
        raise BundleError("ZIP central directory is incomplete")
    _, disk, directory_disk, disk_count, count, directory_size, directory_offset, comment = _END.unpack_from(tail, end)
    if disk or directory_disk or disk_count != count or count == 0xffff:
        raise BundleError("Split and ZIP64 archives are unavailable for selected delivery", 422)
    if end + _END.size + comment != len(tail) or directory_offset + directory_size != offset + end:
        raise BundleError("ZIP central directory is incomplete or unsupported")
    if count > _MAX_ENTRIES or directory_size > _MAX_DIRECTORY_BYTES:
        raise BundleError("ZIP central directory exceeds the inspection limit", 413)
    return count


def _names(archive: ZipFile, count: int) -> dict[str, ZipInfo]:
    entries = archive.infolist()
    if len(entries) != count:
        raise BundleError("ZIP central directory count does not match its contents")
    names: dict[str, ZipInfo] = {}
    explicit_paths: set[str] = set()
    # Track implicit directories too, so a case alias or file/directory collision fails as a unit.
    observed: dict[str, tuple[str, bool]] = {}
    total = 0
    for info in entries:
        name = info.orig_filename.removesuffix("/")
        directory = info.orig_filename.endswith("/")
        mode = (info.external_attr >> 16) & 0o170000
        if mode not in (0, 0o040000 if directory else 0o100000) or info.external_attr & 0x400:
            raise BundleError("ZIP contains an unsupported linked or special entry")
        if info.flag_bits & 0x2061:
            raise BundleError("ZIP contains an encrypted or unsupported entry", 422)
        if info.compress_type not in (ZIP_STORED, ZIP_DEFLATED):
            raise BundleError("ZIP compression method is unsupported for selected delivery", 422)
        key = portable_member_name(name)
        if key in explicit_paths:
            raise BundleError("ZIP contains duplicate normalized member names")
        explicit_paths.add(key)
        parts = name.split("/")
        for depth in range(1, len(parts) + 1):
            part = "/".join(parts[:depth])
            node = (part, depth < len(parts) or directory)
            if observed.setdefault(portable_member_name(part), node) != node:
                raise BundleError("ZIP contains conflicting member names")
        if directory:
            if info.file_size:
                raise BundleError("ZIP directory entry has unexpected content")
            continue
        total += info.file_size
        if info.file_size > _MAX_RATIO * max(1, info.compress_size):
            raise BundleError("ZIP member exceeds the expansion ratio limit", 413)
        names[name] = info
    if total > get_settings().zip_manifest_max_mib * 1024**2:
        raise BundleError("ZIP exceeds the expanded size limit", 413)
    return names


def _members(archive: ZipFile, count: int, asset_id: str) -> dict[ZipMember, ZipInfo]:
    return {
        ZipMember(str(uuid5(NAMESPACE_URL, f"depot:zip:{asset_id}/{name}")), name, info.file_size, info.CRC): info
        for name, info in _names(archive, count).items()
    }


def inspect_zip(source: BinaryIO, asset_id: str) -> tuple[ZipMember, ...]:
    try:
        count = _declared_count(source)
        with ZipFile(source, "r") as archive:
            return tuple(_members(archive, count, asset_id))
    except (BadZipFile, UnicodeError, PathSecurityError, struct.error) as exc:
        raise BundleError("ZIP manifest is invalid") from exc


def write_selected_zip(
    source: BinaryIO,
    output: BinaryIO,
    asset_id: str,
    selected_ids: frozenset[str],
    cancelled: Callable[[], bool],
    *,
    max_bytes: int | None = None,
    timeout_seconds: float | None = None,
    progress: Callable[[int, int], None] | None = None,
) -> None:
    """Write verified selected bytes to caller-owned private scratch."""
    deadline = time.monotonic() + (timeout_seconds or get_settings().zip_export_timeout_seconds)
    budget = max_bytes or get_settings().zip_export_max_mib * 1024**2
    try:
        count = _declared_count(source)
        with ZipFile(source, "r") as archive:
            selected = [
                (member, info) for member, info in _members(archive, count, asset_id).items()
                if member.id in selected_ids
            ]
            if not selected or len(selected) != len(selected_ids):
                raise BundleError("One or more selected components are unavailable", 404)
            total = sum(member.size for member, _ in selected)
            if total + len(selected) * 2304 > budget:
                raise BundleError("Selected components exceed the delivery size limit", 413)
            with ZipFile(output, "w", compression=ZIP_STORED) as result:
                accumulated = 0
                for member, info in selected:
                    if cancelled():
                        raise BundleError("Export cancelled", 409)
                    with archive.open(info) as src, result.open(member.name, "w", force_zip64=member.size >= (1 << 31) - 1) as dst:
                        copied = 0
                        while True:
                            if cancelled():
                                raise BundleError("Export cancelled", 409)
                            if time.monotonic() > deadline:
                                raise BundleError("ZIP delivery exceeded its processing time limit", 503)
                            chunk = src.read(CHUNK_SIZE)
                            if not chunk:
                                break
                            copied += len(chunk)
                            if copied > member.size:
                                raise BundleError("ZIP member size changed during delivery")
                            dst.write(chunk)
                            accumulated += len(chunk)
                            if progress:
                                progress(accumulated, total)
                        if copied != member.size:
                            raise BundleError("ZIP member is incomplete")
    except (BadZipFile, EOFError, UnicodeError, PathSecurityError, struct.error, zlib.error) as exc:
        raise BundleError("ZIP member bytes could not be verified") from exc
