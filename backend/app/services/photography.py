"""Read-only discovery, metadata, and bounded previews for photographic sources."""

from __future__ import annotations

import hashlib
import io
import math
import os
import re
import stat
import struct
import time
import warnings
import xml.etree.ElementTree as ET
from collections import defaultdict
from collections.abc import Mapping
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from tempfile import NamedTemporaryFile
from typing import BinaryIO

from PIL import Image, ImageOps, UnidentifiedImageError
from PIL import __version__ as PILLOW_VERSION

from app.config import get_settings
from app.core.path_guard import PathSecurityError, normalize_relative_path
from app.services.descriptors import slugify
from app.services.discovery import DiscoveryTraversal, DiscoveredAsset, DiscoveredPreview, TraversalStopped
from app.services.handler_contracts import (
    ArtifactJobRequest,
    AssetHandler,
    AuthorizedInput,
    Capability,
    CapabilityState,
    DiscoveryRequest,
    DiscoveryResult,
    GroupResult,
    HandlerCapabilities,
    InspectionResult,
    MetadataField,
    OperationUnavailable,
    ProbeRequest,
    ProbeResult,
    ReadOnlyLibrary,
    RelationshipObservation,
    ResourceLimits,
    ScanStatus,
    SourceRef,
)

IMAGE_FORMATS = {
    "jpg": "JPEG", "jpeg": "JPEG", "png": "PNG", "webp": "WEBP",
    "tif": "TIFF", "tiff": "TIFF", "bmp": "BMP", "avif": "AVIF", "heic": "HEIF",
}
RAW_FORMATS = frozenset({"cr2", "cr3", "nef", "arw", "dng", "raf", "orf", "rw2"})
PHOTO_FORMATS = frozenset(IMAGE_FORMATS) | RAW_FORMATS | {"xmp"}
CAMERA_JPEGS = frozenset({"jpg", "jpeg"})
FINISHED_EDIT = re.compile(r"[ ._-](?:edit(?:ed)?|final|retouched|export(?:ed)?)(?:[ ._-]?\d+)?$", re.IGNORECASE)
MAX_PHOTO_BYTES = 128 * 1024 * 1024
MAX_PHOTO_PIXELS = 48_000_000
MAX_XMP_BYTES = 256 * 1024
MAX_EMBEDDED_BYTES = 12 * 1024 * 1024
MAX_PREVIEW_BYTES = 2 * 1024 * 1024
PREVIEW_SIDE = 1200
FINGERPRINT_WINDOW = 32 * 1024

# EXIF capture and display fields only. Maker notes, serial numbers, GPS,
# personal descriptions and application-specific instructions stay on disk.
EXIF_FIELDS = {
    271: "make", 272: "model", 274: "orientation", 33434: "exposure_seconds",
    33437: "f_number", 34855: "iso", 36867: "capture_time", 36881: "capture_timezone",
    37386: "focal_length_mm", 40961: "color_space", 42036: "lens",
}
XMP_FIELDS = {
    ("http://ns.adobe.com/tiff/1.0/", "Make"): "make",
    ("http://ns.adobe.com/tiff/1.0/", "Model"): "model",
    ("http://ns.adobe.com/tiff/1.0/", "Orientation"): "orientation",
    ("http://ns.adobe.com/exif/1.0/", "ExposureTime"): "exposure_seconds",
    ("http://ns.adobe.com/exif/1.0/", "FNumber"): "f_number",
    ("http://ns.adobe.com/exif/1.0/", "FocalLength"): "focal_length_mm",
    ("http://ns.adobe.com/exif/1.0/", "DateTimeOriginal"): "capture_time",
    ("http://ns.adobe.com/exif/1.0/", "ColorSpace"): "color_space",
    ("http://ns.adobe.com/exif/1.0/", "ISOSpeedRatings"): "iso",
    ("http://ns.adobe.com/exif/1.0/aux/", "Lens"): "lens",
    ("http://cipa.jp/exif/1.0/", "LensModel"): "lens",
    ("http://cipa.jp/exif/1.0/", "PhotographicSensitivity"): "iso",
    ("http://cipa.jp/exif/1.0/", "OffsetTimeOriginal"): "capture_timezone",
}
XMP_NAMES = {
    "{http://ns.adobe.com/xap/1.0/mm/}PreservedFileName",
    "{http://ns.adobe.com/xap/1.0/sType/ResourceRef#}filePath",
}

_IMAGE_ERRORS = (OSError, SyntaxError, ValueError, EOFError, Image.DecompressionBombError)
_AVAILABLE = Capability(CapabilityState.AVAILABLE)


def _extension(path: str | Path) -> str:
    return PurePosixPath(path).suffix.lower().removeprefix(".")


def _field_value(key: str, value):
    if value is None:
        return None
    if key in {"orientation", "iso", "color_space"}:
        try:
            number = int(value)
        except (ValueError, TypeError, OverflowError):
            return None
        if key == "orientation":
            return number if 1 <= number <= 8 else None
        if key == "color_space":
            return {1: "sRGB", 2: "Adobe RGB", 65535: "uncalibrated"}.get(number, str(number))
        return number if 0 < number <= 10_000_000 else None
    if key in {"exposure_seconds", "f_number", "focal_length_mm"}:
        try:
            if isinstance(value, str) and "/" in value:
                numerator, denominator = value.split("/", 1)
                value = float(numerator) / float(denominator)
            number = float(value)
        except (ValueError, TypeError, ZeroDivisionError, OverflowError):
            return None
        return number if math.isfinite(number) and number > 0 else None
    if isinstance(value, bytes):
        value = value.decode("utf-8", errors="replace")
    if not isinstance(value, str):
        return None
    value = " ".join(value.replace("\x00", "").split())[:240]
    if not value:
        return None
    if key == "capture_time":
        # Preserve any recorded timezone, and leave timezone-free captures local.
        value = re.sub(r"^(\d{4}):(\d\d):(\d\d) +", r"\1-\2-\3T", value)
        if not re.match(r"^\d{4}-\d\d-\d\d[T ]\d\d:\d\d:\d\d", value):
            return None
        try:
            return datetime.fromisoformat(value).isoformat()
        except ValueError:
            return None
    if key == "capture_timezone" and not re.fullmatch(r"[+-](?:0\d|1[0-4]):[0-5]\d", value):
        return None
    return value


def _safe_exif(tags: Mapping) -> dict[str, object]:
    return {
        field: normalized
        for tag, field in EXIF_FIELDS.items()
        if (normalized := _field_value(field, tags.get(tag))) is not None
    }


def _image_exif(image: Image.Image) -> dict[str, object]:
    try:
        tags = image.getexif()
        return _safe_exif({**dict(tags), **tags.get_ifd(34665)})
    except (OSError, SyntaxError, ValueError, TypeError, IndexError, struct.error):
        return {}


def _xmp_metadata_from_stream(stream: BinaryIO, max_input: int) -> dict[str, object]:
    # The parser accepts UTF-8 XMP only. Reject DTD and entity declarations
    # before parsing and never follow links mentioned by sidecar content.
    limit = min(MAX_XMP_BYTES, max_input)
    blob = stream.read(limit + 1)
    if len(blob) > limit:
        return {"metadata_status": "input_limit", "preview_status": "sidecar"}
    try:
        xml = blob.decode("utf-8-sig")
        if "\x00" in xml or "<!DOCTYPE" in xml.upper() or "<!ENTITY" in xml.upper():
            raise ValueError("XMP declarations are not supported")
        root = ET.fromstring(xml)
    except (UnicodeError, ET.ParseError, ValueError):
        return {"metadata_status": "invalid_or_unsupported", "preview_status": "sidecar"}

    accepted = {f"{{{namespace}}}{key}": field for (namespace, key), field in XMP_FIELDS.items()}
    fields: dict[str, object] = {}
    originals: set[str] = set()
    for element in root.iter():
        text = element.text
        if element.tag in accepted and not (text or "").strip():
            text = element.findtext(".//{http://www.w3.org/1999/02/22-rdf-syntax-ns#}li")
        for key, value in [(element.tag, text), *element.attrib.items()]:
            if key in accepted and (normalized := _field_value(accepted[key], value)) is not None:
                fields.setdefault(accepted[key], normalized)
            if key in XMP_NAMES and value:
                candidate = value.strip()
                if (
                    0 < len(candidate) <= 255 and all(char not in candidate for char in "/\\:\x00")
                    and _extension(candidate) in RAW_FORMATS | CAMERA_JPEGS
                ):
                    originals.add(candidate)
    if len(originals) == 1:
        fields["original_filename"] = originals.pop()
    return {**fields, "metadata_status": "available", "preview_status": "sidecar"}


def _xmp_metadata(path: Path, max_input: int) -> dict[str, object]:
    with path.open("rb") as stream:
        return _xmp_metadata_from_stream(stream, max_input)


class _TiffMetadata:
    """Read selected classic-TIFF tags and JPEG preview locations without developing RAW pixels."""

    _FORMATS = {1: "B", 3: "H", 4: "I", 5: "II", 7: "B", 9: "i", 10: "ii"}
    _READ_TAGS = frozenset(EXIF_FIELDS) | {
        254, 256, 257, 259, 262, 273, 279, 330, 513, 514, 34665, 50706,
    }

    def __init__(self, stream: BinaryIO, size: int):
        self.stream = stream
        self.size = size
        self.byte_budget = 96 * 1024
        self.order = "<"
        self.ifds: list[dict[int, object]] = []
        self.exif: dict[int, object] = {}

    def _read(self, offset: int, size: int) -> bytes:
        if offset < 0 or size < 0 or offset + size > self.size or size > self.byte_budget:
            raise ValueError("TIFF metadata lies outside its bounds")
        self.byte_budget -= size
        self.stream.seek(offset)
        data = self.stream.read(size)
        if len(data) != size:
            raise ValueError("TIFF metadata is truncated")
        return data

    def _ifd(self, offset: int) -> tuple[dict[int, object], int]:
        count, = struct.unpack(self.order + "H", self._read(offset, 2))
        if count > 512:
            raise ValueError("TIFF directory has too many entries")
        blob = self._read(offset + 2, count * 12 + 4)
        tags: dict[int, object] = {}
        for index in range(count):
            tag, kind, amount, inline = struct.unpack_from(self.order + "HHI4s", blob, index * 12)
            if tag not in self._READ_TAGS or not 0 < amount <= (512 if kind == 2 else 16):
                continue
            fmt = self._FORMATS.get(kind)
            if kind != 2 and fmt is None:
                continue
            size = amount if kind == 2 else struct.calcsize(self.order + fmt) * amount
            value = inline[:size] if size <= 4 else self._read(struct.unpack(self.order + "I", inline)[0], size)
            if kind == 2:
                tags[tag] = value.split(b"\x00", 1)[0]
            elif kind in (5, 10):
                num, den = struct.unpack_from(self.order + fmt, value)
                if den:
                    tags[tag] = num / den
            else:
                values = struct.unpack(self.order + fmt * amount, value)
                tags[tag] = values[0] if amount == 1 else values
        next_ifd, = struct.unpack_from(self.order + "I", blob, count * 12)
        return tags, next_ifd

    def inspect(self, extension: str) -> None:
        header = self._read(0, 8)
        if header[:2] not in {b"II", b"MM"}:
            raise ValueError("RAW does not contain a supported TIFF directory")
        self.order = "<" if header.startswith(b"II") else ">"
        magic, first = struct.unpack_from(self.order + "HI", header, 2)
        if magic != 42:
            raise ValueError("RAW does not contain a supported TIFF directory")
        pending = [first]
        seen: set[int] = set()
        while pending and len(seen) < 8:
            offset = pending.pop(0)
            if offset < 8 or offset in seen:
                continue
            seen.add(offset)
            tags, next_ifd = self._ifd(offset)
            self.ifds.append(tags)
            if (exif_offset := tags.get(34665)) and isinstance(exif_offset, int) and exif_offset not in seen:
                seen.add(exif_offset)
                fields, _ = self._ifd(exif_offset)
                self.exif.update(fields)
            sub_ifds = tags.get(330, ())
            pending.extend((sub_ifds,) if isinstance(sub_ifds, int) else sub_ifds)
            pending.append(next_ifd)
        if not self.ifds or (extension == "dng" and 50706 not in self.ifds[0]):
            raise ValueError("DNG version or RAW image directory was not found")

    def fields(self) -> dict[str, object]:
        first = self.ifds[0]
        pixel_dirs = [d for d in self.ifds if d.get(262) in {32803, 34892}] or [first]
        main = max(pixel_dirs, key=lambda d: _uint(d.get(256)) * _uint(d.get(257)))
        fields = _safe_exif({**first, **main, **self.exif})
        if _uint(main.get(256)) and _uint(main.get(257)):
            fields.update(width=main[256], height=main[257])
        return fields

    def preview_location(self) -> tuple[int, int] | None:
        for directory in self.ifds:
            offset, length = directory.get(513), directory.get(514)
            if not offset and directory.get(259) == 7 and directory.get(262) not in {32803, 34892}:
                offset, length = directory.get(273), directory.get(279)
            if (
                isinstance(offset, int) and isinstance(length, int) and offset >= 8
                and 4 <= length <= MAX_EMBEDDED_BYTES and offset + length <= self.size
            ):
                self.stream.seek(offset)
                if self.stream.read(3) == b"\xff\xd8\xff":
                    return offset, length
        return None

    def preview_bytes(self) -> bytes | None:
        location = self.preview_location()
        if location is None:
            return None
        offset, length = location
        self.stream.seek(offset)
        content = self.stream.read(length)
        return content if len(content) == length else None


def _uint(value) -> int:
    return value if isinstance(value, int) and value > 0 else 0


def _effective_max_pixels(limits: ResourceLimits | None = None) -> int:
    configured = get_settings().max_image_pixels
    if Image.MAX_IMAGE_PIXELS is None or Image.MAX_IMAGE_PIXELS != configured:
        Image.MAX_IMAGE_PIXELS = configured
    warnings.filterwarnings("ignore", category=Image.DecompressionBombWarning)
    if limits and limits.max_pixels:
        return min(configured, limits.max_pixels)
    return configured


def _open_finished_photo(path: Path, extension: str) -> Image.Image:
    _effective_max_pixels()
    return Image.open(path, formats=[IMAGE_FORMATS[extension]])


def _within_pixels(image: Image.Image, limits: ResourceLimits) -> bool:
    return 0 < image.width * image.height <= _effective_max_pixels(limits)


def _photo_metadata_from_stream(
    stream: BinaryIO, extension: str, size: int, limits: ResourceLimits,
) -> dict[str, object]:
    max_input = min(MAX_PHOTO_BYTES, limits.max_input_bytes or MAX_PHOTO_BYTES)
    source, version = "Pillow EXIF", PILLOW_VERSION
    stream.seek(0)
    if extension == "xmp":
        fields = _xmp_metadata_from_stream(stream, max_input)
        source, version = "XMP sidecar", "1"
    elif not get_settings().optional_decoders_enabled:
        return {"metadata_status": "decoder_unavailable", "preview_status": "decoder_unavailable", "provenance": {}}
    elif size > max_input:
        fields = {"metadata_status": "input_limit", "preview_status": "input_limit"}
    elif extension in RAW_FORMATS:
        source, version = "RAW TIFF metadata", "1"
        try:
            raw = _TiffMetadata(stream, size)
            raw.inspect(extension)
            fields = raw.fields()
            fields["metadata_status"] = "available"
            fields["preview_status"] = "decoder_unavailable"
            if raw.preview_location() is not None:
                fields.update(preview_status="available", preview_origin="embedded")
        except (ValueError, struct.error):
            fields = {"metadata_status": "decoder_unavailable", "preview_status": "decoder_unavailable"}
    else:
        try:
            _effective_max_pixels(limits)
            with Image.open(stream, formats=[IMAGE_FORMATS[extension]]) as image:
                fields = _image_exif(image)
                fields.update(
                    detected_format=image.format,
                    width=image.width,
                    height=image.height,
                    color_mode=image.mode,
                    embedded_color_profile=bool(image.info.get("icc_profile")),
                    metadata_status="available",
                    preview_status="available" if _within_pixels(image, limits) else "input_limit",
                    preview_origin="decoded",
                )
        except Image.DecompressionBombError:
            fields = {"metadata_status": "input_limit", "preview_status": "input_limit"}
        except _IMAGE_ERRORS + (KeyError,):
            status = "decoder_unavailable" if IMAGE_FORMATS[extension] not in Image.OPEN else "invalid_or_unsupported"
            fields = {"metadata_status": status, "preview_status": status}
    if capture := fields.get("capture_time"):
        dt = datetime.fromisoformat(str(capture))
        if dt.tzinfo is not None:
            offset = dt.strftime("%z")
            fields.setdefault("capture_timezone", f"{offset[:3]}:{offset[3:]}")
    extracted = datetime.now(timezone.utc).isoformat()
    fields["provenance"] = {
        key: {"source": source, "tool_version": version, "extracted_at": extracted}
        for key in fields if key not in {"metadata_status", "preview_status", "preview_origin"}
    }
    return fields


def _photo_metadata(path: Path, extension: str, size: int, limits: ResourceLimits) -> dict[str, object]:
    if extension != "xmp" and not get_settings().optional_decoders_enabled:
        return {"metadata_status": "decoder_unavailable", "preview_status": "decoder_unavailable", "provenance": {}}
    with path.open("rb") as stream:
        return _photo_metadata_from_stream(stream, extension, size, limits)


def _revision_from_stream(
    stream: BinaryIO, info: os.stat_result, extension: str, limits: ResourceLimits,
) -> str:
    digest = hashlib.sha256(f"{info.st_size}:{info.st_mtime_ns}:{info.st_ctime_ns}:".encode("ascii"))
    budget = limits.max_input_bytes or MAX_PHOTO_BYTES
    stream.seek(0)
    if extension == "xmp":
        digest.update(stream.read(min(MAX_XMP_BYTES, budget)))
    else:
        # Use both ends for modest SMB traffic. The stat phase catches ordinary
        # replacements and middle-only edits without reading whole RAW files.
        window = min(FINGERPRINT_WINDOW, budget // 2)
        if window > 0:
            digest.update(stream.read(window))
            if info.st_size > window:
                stream.seek(max(window, info.st_size - window))
                digest.update(stream.read(window))
    return digest.hexdigest()


def _revision(path: Path, info: os.stat_result, extension: str, limits: ResourceLimits) -> str:
    with path.open("rb") as stream:
        return _revision_from_stream(stream, info, extension, limits)


def _identity(info: os.stat_result) -> tuple[int, int, int, int, int]:
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def _open_raw_photo(path: Path, extension: str, size: int) -> tuple[Image.Image, int]:
    with path.open("rb") as stream:
        raw = _TiffMetadata(stream, size)
        raw.inspect(extension)
        picture = raw.preview_bytes()
        orientation = _uint(raw.fields().get("orientation"))
    if picture is None:
        raise UnidentifiedImageError("Embedded RAW preview is unavailable")
    return Image.open(io.BytesIO(picture), formats=["JPEG"]), orientation


def render_photo_preview(
    source: Path, output: Path, *, limits: ResourceLimits | None = None,
) -> tuple[int, int] | None:
    """Render a metadata-free WebP into the cache path chosen by the catalog worker."""
    limits = limits or ResourceLimits()
    extension = _extension(source)
    if extension not in PHOTO_FORMATS or extension == "xmp":
        return None
    if not get_settings().optional_decoders_enabled:
        return None
    try:
        source_info = source.lstat()
    except OSError:
        return None
    if not stat.S_ISREG(source_info.st_mode) or source_info.st_size > min(MAX_PHOTO_BYTES, limits.max_input_bytes or MAX_PHOTO_BYTES):
        return None
    if output.suffix.lower() != ".webp" or output.resolve().is_relative_to(source.resolve().parent):
        raise ValueError("Photography previews require a separate WebP cache path")
    started = time.monotonic()
    try:
        if extension in RAW_FORMATS:
            image, fallback_orientation = _open_raw_photo(source, extension, source_info.st_size)
        else:
            image, fallback_orientation = _open_finished_photo(source, extension), 0
        with image:
            if not _within_pixels(image, limits):
                return None
            if fallback_orientation and not image.getexif().get(274):
                image.getexif()[274] = fallback_orientation
            thumbnail = ImageOps.exif_transpose(image)
            thumbnail.thumbnail((PREVIEW_SIDE, PREVIEW_SIDE))
            rendered = thumbnail.convert("RGBA" if "A" in thumbnail.getbands() else "RGB")
            rendered.info.clear()
            encoded = io.BytesIO()
            rendered.save(encoded, format="WEBP", quality=82, method=2)
    except _IMAGE_ERRORS + (KeyError, TypeError, OverflowError, struct.error):
        return None
    if encoded.tell() > min(MAX_PREVIEW_BYTES, limits.max_output_bytes or MAX_PREVIEW_BYTES):
        return None
    if limits.timeout_seconds is not None and time.monotonic() - started > limits.timeout_seconds:
        return None
    try:
        # atime may change on read. The source identity and content stat must stay fixed.
        after = source.lstat()
    except OSError:
        return None
    if _identity(after) != _identity(source_info):
        return None
    output.parent.mkdir(parents=True, exist_ok=True)
    # Only unlink a temporary file created by this operation.
    with NamedTemporaryFile(mode="wb", dir=output.parent, prefix=".preview-", suffix=".tmp", delete=False) as temporary:
        temporary_path = Path(temporary.name)
        try:
            temporary.write(encoded.getbuffer())
            temporary.close()
            temporary_path.replace(output)
        finally:
            temporary.close()
            temporary_path.unlink(missing_ok=True)
    return rendered.size


def _photo_item(
    path: Path,
    relative: str,
    info: os.stat_result,
    limits: ResourceLimits,
    *,
    stream: BinaryIO | None = None,
) -> DiscoveredAsset | None:
    extension = _extension(path)
    if extension not in PHOTO_FORMATS:
        return None
    if not stat.S_ISREG(info.st_mode):
        return None
    if stream is not None:
        fingerprint = _revision_from_stream(stream, info, extension, limits)
        fields = _photo_metadata_from_stream(stream, extension, info.st_size, limits)
    else:
        with path.open("rb") as opened:
            fingerprint = _revision_from_stream(opened, info, extension, limits)
            fields = _photo_metadata_from_stream(opened, extension, info.st_size, limits)
    if _identity(path.lstat()) != _identity(info):
        raise OSError("Photography source changed during discovery")
    item = DiscoveredAsset(
        relative_path=relative, title=path.stem, original_name=path.name, slug=slugify(path.stem),
        category_slug="photography", subcategory=None, package_format=extension,
        total_size_bytes=info.st_size, file_count=1, source_mtime=info.st_mtime,
        content_fingerprint=fingerprint, technical_metadata={"photography": fields},
        previews=[DiscoveredPreview("image", relative, True)] if fields["preview_status"] == "available" else [],
        kind="photo_sidecar" if extension == "xmp" else "photo", handler_id="photography",
    )
    return item


def _capture_evidence(raw: DiscoveredAsset, jpeg: DiscoveredAsset) -> str:
    r = raw.technical_metadata["photography"]
    j = jpeg.technical_metadata["photography"]
    compared = set()
    for key in ("make", "model", "capture_time", "capture_timezone"):
        left, right = r.get(key), j.get(key)
        if not isinstance(left, str) or not isinstance(right, str):
            continue
        if key == "capture_time":
            left, right = (datetime.fromisoformat(value).replace(tzinfo=None).isoformat() for value in (left, right))
        if left.casefold() != right.casefold():
            return "conflicting"
        compared.add(key)
    return "matching" if {"make", "model", "capture_time"} <= compared else "incomplete"


def _relationship(
    parent: DiscoveredAsset, child: DiscoveredAsset, role: str, evidence: str, *,
    accepted: bool, sidecar: DiscoveredAsset | None = None,
) -> RelationshipObservation:
    values = [parent.relative_path, child.relative_path, role, parent.content_fingerprint, child.content_fingerprint, evidence]
    if sidecar is not None:
        values.append(sidecar.content_fingerprint)
    revision = hashlib.sha256("\0".join(values).encode("utf-8")).hexdigest()
    return RelationshipObservation(
        parent.relative_path, child.relative_path, role, "photography", evidence, revision,
        1.0 if accepted else 0.5, "accepted" if accepted else "suggested",
    )


class PhotographyHandler(AssetHandler):
    handler_id = "photography"
    revision = "1"
    capabilities = HandlerCapabilities(metadata=_AVAILABLE, preview=_AVAILABLE)

    def __init__(self, max_items: int | None = None, *, excluded_packages: tuple[str, ...] = ()):
        self.max_items = max_items
        self.excluded_packages = frozenset(excluded_packages)

    def probe(self, request: ProbeRequest) -> ProbeResult | None:
        extension = _extension(request.filename)
        if extension not in PHOTO_FORMATS:
            return None
        capabilities = self.capabilities
        if extension == "xmp":
            capabilities = replace(capabilities, preview=Capability(CapabilityState.UNSUPPORTED, "XMP stores metadata"))
        elif not get_settings().optional_decoders_enabled:
            reason = "Optional image decoders disabled"
            capabilities = replace(
                capabilities,
                metadata=Capability(CapabilityState.TOOL_MISSING, reason),
                preview=Capability(CapabilityState.TOOL_MISSING, reason),
            )
        elif extension in RAW_FORMATS:
            capabilities = replace(capabilities, preview=Capability(
                CapabilityState.TOOL_MISSING, "Check for a supported embedded preview or an authorized companion",
            ))
        elif IMAGE_FORMATS[extension] not in Image.OPEN:
            Image.init()
            if IMAGE_FORMATS[extension] not in Image.OPEN:
                capabilities = replace(capabilities, preview=Capability(
                    CapabilityState.TOOL_MISSING, "Image decoder unavailable",
                ))
        return ProbeResult(
            self.handler_id, self.revision, "photo_sidecar" if extension == "xmp" else "photo",
            extension, capabilities, ("recognized filename extension",),
        )

    def discover(self, reader: ReadOnlyLibrary, request: DiscoveryRequest) -> DiscoveryResult:
        return self._scan(reader, request, request.subtree, walk=True)

    def discover_one(self, reader: ReadOnlyLibrary, request: DiscoveryRequest, relative_path: str) -> DiscoveryResult:
        return self._scan(reader, request, relative_path, walk=False)

    def _scan(self, reader: ReadOnlyLibrary, request: DiscoveryRequest, start: str, *, walk: bool) -> DiscoveryResult:
        traversal = DiscoveryTraversal(reader.configured_root, request)
        initial = normalize_relative_path(start)
        pending = [initial]
        assets: list[DiscoveredAsset] = []
        if request.cursor is not None:
            traversal.gap(reader.configured_root / initial, "cursor_unsupported")
            return DiscoveryResult((), replace(traversal.coverage(), next_cursor=request.cursor))
        try:
            traversal.check(reader.configured_root / initial, entry=True)
            while pending:
                relative = pending.pop()
                lexical_path = reader.configured_root / relative
                traversal.check(lexical_path)
                if relative in self.excluded_packages or any(
                    parent.as_posix() in self.excluded_packages for parent in PurePosixPath(relative).parents
                ):
                    traversal.exclude(lexical_path, "handled_as_package")
                    continue
                if PurePosixPath(relative).name.startswith("._") or PurePosixPath(relative).name == "__MACOSX":
                    traversal.exclude(lexical_path, "ignored_by_library")
                    continue
                if self.max_items is not None and len(assets) >= self.max_items:
                    traversal.gap(lexical_path, "sample_limit")
                    break
                try:
                    if "\\" in relative or normalize_relative_path(relative) != relative:
                        raise PathSecurityError("Invalid relative photo path")
                    path = reader.resolve_path(relative)
                    info = path.lstat()
                    if stat.S_ISDIR(info.st_mode):
                        traversal.note_dir(relative)
                        if walk:
                            names = []
                            for child in reader.children(relative):
                                traversal.check(reader.configured_root / child, entry=True)
                                names.append(child)
                            pending.extend(sorted(names, key=lambda item: (item.casefold(), item), reverse=True))
                        continue
                    if (item := _photo_item(path, relative, info, request.limits)) is not None:
                        assets.append(item)
                        traversal.note_asset(item.relative_path)
                except PathSecurityError:
                    traversal.exclude(lexical_path, "linked_or_unsafe_source")
                except FileNotFoundError:
                    if relative == initial and not walk:
                        # Establish absence by enumerating the selected file's parent.
                        # ENOENT alone cannot distinguish an unavailable share.
                        parent = PurePosixPath(relative).parent
                        try:
                            containing_reader = ReadOnlyLibrary(reader.library_id, reader.configured_root)
                            for name in containing_reader.children(parent.as_posix()):
                                traversal.check(reader.configured_root / name, entry=True)
                                if name == relative:
                                    traversal.gap(lexical_path, "source_unreadable")
                                    break
                        except (OSError, PathSecurityError):
                            traversal.gap(lexical_path, "source_unreadable")
                    else:
                        traversal.gap(lexical_path, "source_unreadable")
                except OSError:
                    traversal.gap(lexical_path, "source_unreadable")
            traversal.check(reader.configured_root / initial)
        except TraversalStopped as stopped:
            traversal.status = stopped.status
        if walk and initial in traversal.gaps and not assets and traversal.status == ScanStatus.COMPLETE:
            traversal.status = ScanStatus.FAILED
        traversal.maybe_report(force=True)
        coverage = traversal.coverage()
        return DiscoveryResult(
            tuple(assets), coverage,
            tuple(f"{gap.reason}: {gap.relative_path or '.'}" for gap in coverage.gaps[:50]),
        )

    def group(self, assets: tuple[DiscoveredAsset, ...], prior_links: tuple[RelationshipObservation, ...] = ()) -> GroupResult:
        # Group by exact directory identity. Reusing a filename elsewhere supplies no evidence.
        folders: dict[str, list[DiscoveredAsset]] = defaultdict(list)
        for asset in assets:
            if asset.handler_id == self.handler_id:
                folders[PurePosixPath(asset.relative_path).parent.as_posix()].append(asset)
        relationships: list[RelationshipObservation] = []
        for items in folders.values():
            relationships.extend(_folder_relationships(items))
        return GroupResult(assets, tuple(sorted(relationships, key=lambda rel: (rel.parent_key, rel.child_key, rel.role))))

    def inspect(
        self, reader: ReadOnlyLibrary, source: SourceRef, allowed_fields: frozenset[str],
    ) -> InspectionResult:
        path = reader.resolve_path(source.relative_path)
        extension = _extension(path)
        if extension not in PHOTO_FORMATS:
            return InspectionResult(source, {}, warnings=("Unsupported photography format",))
        observed = _photo_metadata(path, extension, path.stat().st_size, ResourceLimits())
        origins = observed.pop("provenance")
        return InspectionResult(source, {
            field: MetadataField(value, **origins[field])
            for field, value in observed.items()
            if field in allowed_fields and field in origins
        })

    def preview(
        self, source: AuthorizedInput, profile: str, limits: ResourceLimits,
    ) -> ArtifactJobRequest | OperationUnavailable:
        ext = _extension(source.source.relative_path)
        if ext == "xmp" or ext not in PHOTO_FORMATS:
            return OperationUnavailable(Capability(CapabilityState.UNSUPPORTED, "No image source"))
        return ArtifactJobRequest("preview", (source,), profile, limits)


def _folder_relationships(items: list[DiscoveredAsset]) -> list[RelationshipObservation]:
    images = [item for item in items if item.package_format != "xmp"]
    sidecars = [item for item in items if item.package_format == "xmp"]
    by_stem: dict[str, list[DiscoveredAsset]] = defaultdict(list)
    by_name: dict[str, list[DiscoveredAsset]] = defaultdict(list)
    for image in images:
        by_stem[PurePosixPath(image.relative_path).stem.casefold()].append(image)
        by_name[image.original_name.casefold()].append(image)
    rels: list[RelationshipObservation] = []
    originals: dict[str, DiscoveredAsset] = {}
    for siblings in by_stem.values():
        raws = [item for item in siblings if item.package_format in RAW_FORMATS]
        jpegs = [item for item in siblings if item.package_format in CAMERA_JPEGS]
        for raw in raws:
            for jpeg in jpegs:
                corroboration = _capture_evidence(raw, jpeg)
                if corroboration == "conflicting":
                    continue
                confirmed = len(raws) == len(jpegs) == 1 and corroboration == "matching"
                reason = (
                    "Same folder and stem with matching camera and capture time" if confirmed
                    else "Same folder and stem without a unique, corroborated match"
                )
                rels.append(_relationship(raw, jpeg, "camera_jpeg", reason, accepted=confirmed))
                if confirmed:
                    originals[jpeg.relative_path] = raw
    sidecars_by_target: dict[str, list[DiscoveredAsset]] = defaultdict(list)
    for sidecar in sidecars:
        stem = PurePosixPath(sidecar.relative_path).stem.casefold()
        exact = by_name.get(stem)
        matches = exact or by_stem.get(stem, [])
        parents = {
            originals.get(item.relative_path, item).relative_path: originals.get(item.relative_path, item)
            for item in matches
        }
        for parent in parents.values():
            confirmed = len(parents) == 1
            reason = "Unique same-folder sidecar target" if confirmed else "Multiple possible same-folder sidecar targets"
            rels.append(_relationship(parent, sidecar, "sidecar", reason, accepted=confirmed))
            if confirmed:
                sidecars_by_target[parent.relative_path].append(sidecar)
    for edit in images:
        if edit.package_format in RAW_FORMATS or edit.relative_path in originals:
            continue
        stem = PurePosixPath(edit.relative_path).stem.casefold()
        base = FINISHED_EDIT.sub("", stem)
        possible = [item for item in by_stem.get(base, []) if item.package_format in RAW_FORMATS | CAMERA_JPEGS
                    and item.relative_path != edit.relative_path]
        derivations = sidecars_by_target[edit.relative_path]
        named = {
            str(item.technical_metadata["photography"]["original_filename"]).casefold(): item
            for item in derivations if "original_filename" in item.technical_metadata["photography"]
        }
        if len(named) == 1:
            filename, sidecar = next(iter(named.items()))
            targets = [item for item in by_name.get(filename, []) if item.relative_path != edit.relative_path]
            if len(targets) == 1:
                original = originals.get(targets[0].relative_path, targets[0])
                rels.append(_relationship(original, edit, "finished_edit", "XMP names an original in this folder",
                                          accepted=True, sidecar=sidecar))
                continue
        if base == stem and edit.package_format in CAMERA_JPEGS:
            # Same-stem camera JPEGs have already been handled as originals.
            # A conflicting capture must not be reinterpreted as a finished edit.
            continue
        parents = {
            originals.get(item.relative_path, item).relative_path: originals.get(item.relative_path, item)
            for item in possible
        }
        for original in parents.values():
            rels.append(_relationship(original, edit, "finished_edit", "Matching edit filename in this folder",
                                      accepted=False))
    return rels
