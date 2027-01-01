"""Deterministic L1 classification for independently usable creative files."""

from __future__ import annotations

import re
import time
import zlib
from dataclasses import dataclass, replace
from pathlib import PurePosixPath
from typing import Any, Callable
from xml.parsers import expat

from app.services.workflow_formats import WORKFLOW_REVISION, inspect_workflow


@dataclass(frozen=True, slots=True)
class Format:
    kind: str
    applications: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class Classification:
    format: str
    kind: str
    applications: tuple[str, ...]
    evidence: str
    confidence: str
    container: str | None = None
    adapter_id: str | None = None
    revision: str = "1"
    details: dict[str, Any] | None = None


@dataclass(frozen=True, slots=True)
class ApplicationProbe:
    adapter_id: str
    revision: str
    extensions: frozenset[str]
    containers: frozenset[str]
    inspect: Callable[[str, str | None, bytes, bool, float], Classification | None]


# Application names describe typical consumers, with the evidence kept alongside them.
_FAMILIES = (
    ("image", "jpg jpeg png gif webp bmp tif tiff heic heif avif", ()),
    ("camera_original", "cr2 cr3 nef arw dng raf orf rw2", ()),
    ("sidecar", "xmp", ("adobe-lightroom", "adobe-photoshop")),
    ("archive", "zip 7z rar tar gz tgz tar.gz", ()),
    ("unreal_project", "uproject uplugin", ("unreal",)),
    ("unreal_content", "uasset umap", ("unreal",)),
    ("unity_project", "unitypackage unity prefab", ("unity",)),
    ("godot_project", "godot tres tscn", ("godot",)),
    ("model", "blend", ("blender",)),
    ("model", "c4d", ("cinema4d",)),
    ("model", "ma mb", ("maya",)),
    ("model", "max", ("3dsmax",)),
    ("model", "hip hipnc", ("houdini",)),
    ("model", "fbx obj mtl gltf glb usd usda usdc usdz abc stl", ("blender", "maya")),
    ("vector", "dxf", ()),
    ("video", "mov mp4 mxf mkv avi webm", ()),
    ("audio", "wav aif aiff flac mp3 ogg m4a", ()),
    ("texture", "exr hdr tga dds", ()),
    ("design_document", "psd psb", ("adobe-photoshop",)),
    ("vector", "ai eps svg", ("adobe-illustrator",)),
    ("design_document", "indd idml", ("adobe-indesign",)),
    ("motion_project", "aep aepx aet", ("adobe-after-effects",)),
    ("video_project", "prproj", ("adobe-premiere-pro",)),
    ("template", "mogrt", ("adobe-after-effects", "adobe-premiere-pro")),
    ("preset", "prfpset", ("adobe-premiere-pro",)),
    ("material_project", "sbs sbsar", ("substance-3d-designer",)),
    ("material_project", "spp", ("substance-3d-painter",)),
    ("video_project", "drp dra drt drfx", ("davinci-resolve",)),
    ("motion_project", "comp setting", ("davinci-resolve", "fusion")),
    ("preset", "drx", ("davinci-resolve",)),
    ("font", "otf ttf ttc woff woff2 eot", ()),
    ("lut", "cube 3dl look", ()),
    ("preset", "ffx", ("adobe-after-effects",)),
    ("preset", "atn abr asl pat grd csh aco", ("adobe-photoshop",)),
    ("preset", "lrtemplate dcp", ("adobe-lightroom",)),
    ("document", "ppt pptx", ("powerpoint",)),
    ("document", "key pages numbers", ("apple-iwork",)),
    ("template", "potx", ("powerpoint",)),
    ("document", "doc docx", ("word",)),
    ("document", "pdf txt md rtf csv", ()),
    ("data", "json", ()),
    ("software", "exe dll msi app", ()),
)
_FORMATS = {
    extension: Format(kind, applications)
    for kind, extensions, applications in _FAMILIES
    for extension in extensions.split()
}
_PDF_MAGIC = b"%PDF-"
_GZIP_MAGIC = b"\x1f\x8b"


def file_extension(filename: str) -> str:
    lower = filename.casefold()
    return "tar.gz" if lower.endswith(".tar.gz") else PurePosixPath(lower).suffix.removeprefix(".")


def _signature(sample: bytes) -> str | None:
    if sample[:4] == b"8BPS" and sample[4:6] in (b"\0\1", b"\0\2"):
        return "psd" if sample[5] == 1 else "psb"
    if sample[:4] == b"RIFF":
        return {b"WEBP": "webp", b"WAVE": "wav", b"AVI ": "avi"}.get(sample[8:12])
    if sample[4:8] == b"ftyp":
        return {
            b"avif": "avif", b"avis": "avif", b"heic": "heic", b"heix": "heic",
            b"qt  ": "mov", b"isom": "mp4", b"mp42": "mp4", b"M4A ": "m4a",
        }.get(sample[8:12])
    if sample[:4] == b"FORM" and sample[8:12] in (b"AIFF", b"AIFC"):
        return "aiff"
    if sample[:4] == b"II*\x00" or sample[:4] == b"MM\x00*":
        return "tif"
    if sample[:2] == b"BM" and len(sample) >= 14 and sample[6:10] == b"\x00\x00\x00\x00":
        return "bmp"
    signatures = (
        (b"\x89PNG\r\n\x1a\n", "png"), (b"\xff\xd8\xff", "jpg"), (_PDF_MAGIC, "pdf"),
        (b"GIF87a", "gif"), (b"GIF89a", "gif"),
        (b"\x37\x7a\xbc\xaf\x27\x1c", "7z"), (b"Rar!\x1a\x07", "rar"),
        (b"PK\x03\x04", "zip"), (b"PK\x05\x06", "zip"), (b"BLENDER", "blend"),
        (b"glTF", "glb"), (b"#usda ", "usda"), (b"PXR-USDC", "usdc"),
        (b"Kaydara FBX Binary  \x00", "fbx"), (b"#?RADIANCE", "hdr"),
        (b"OTTO", "otf"), (b"wOFF", "woff"), (b"wOF2", "woff2"), (b"ttcf", "ttc"),
        (b"fLaC", "flac"), (b"OggS", "ogg"), (b"ID3", "mp3"),
        (b"\x1a\x45\xdf\xa3", "mkv"), (_GZIP_MAGIC, "gz"),
        (b"DDS ", "dds"), (b"\x76\x2f\x31\x01", "exr"),
        (b"AutoCAD Binary DXF\r\n\x1a\0", "dxf"),
    )
    return next((format_name for header, format_name in signatures if sample.startswith(header)), None)


_PDF_HEADER = re.compile(rb"%PDF-[0-9]\.[0-9](?=[\r\n])")
_ILLUSTRATOR_PRIVATE_DATA = re.compile(
    rb"/AI(?:PDF)?PrivateData[0-9]*[ \t\r\n]+(?:[0-9]+[ \t\r\n]+[0-9]+[ \t\r\n]+R\b|<<)"
)
_APPLICATION_PROBE_BYTES = 64 * 1024
_PREMIERE_MAX_XML_BYTES = 2 * 1024 * 1024
_PREMIERE_MAX_INFLATION_RATIO = 128
_PREMIERE_MAX_XML_DEPTH = 64
_PREMIERE_PROBE_SECONDS = 0.25
_GZIP_FORMATS = frozenset({"tar.gz", "tgz", "unitypackage"})


def _illustrator_pdf(
    extension: str, container: str | None, sample: bytes, complete: bool, _deadline: float,
) -> Classification | None:
    if container != "pdf":
        return None
    if not _PDF_HEADER.match(sample):
        return Classification("pdf", "document", (), "pdf_header_invalid", "tentative", "pdf")
    if _ILLUSTRATOR_PRIVATE_DATA.search(sample):
        if complete and not sample.rstrip().endswith(b"%%EOF"):
            return Classification("pdf", "document", (), "pdf_truncated", "tentative", "pdf")
        if extension == "pdf":
            return Classification("pdf", "document", ("adobe-illustrator",), "illustrator_private_data", "high", "pdf")
        return Classification("ai", "vector", ("adobe-illustrator",), "illustrator_private_data", "high", "pdf")
    if extension == "ai":
        return Classification("ai", "vector", ("adobe-illustrator",), "pdf_container_extension_only", "tentative", "pdf")
    return None


class _PremiereProbeStopped(Exception):
    pass


def _is_application_xml(payload: bytes, deadline: float, *, premiere: bool) -> bool:
    depth = 0
    root_matches = False
    project_found = False
    parser = expat.ParserCreate()

    def start(name, attrs):
        nonlocal depth, root_matches, project_found
        depth += 1
        if depth > _PREMIERE_MAX_XML_DEPTH:
            raise _PremiereProbeStopped("premiere_depth_limit")
        if depth == 1:
            root_matches = (name == "PremiereData" and attrs.get("Version", "").isdigit()) if premiere else (
                name == "resolve_davinci_resolve"
            )
        if premiere and depth == 2 and root_matches and name == "Project":
            project_found |= bool(
                attrs.get("Version", "").isdigit() and (attrs.get("ObjectID", "").isdigit() or attrs.get("ObjectUID"))
            )
        elif not premiere and root_matches and depth == 2 and name == "grade":
            project_found = True

    def end(_name):
        nonlocal depth
        depth -= 1

    def disallow_doctype(*_args):
        raise _PremiereProbeStopped("premiere_doctype")

    parser.StartElementHandler = start
    parser.EndElementHandler = end
    parser.StartDoctypeDeclHandler = disallow_doctype
    parser.ExternalEntityRefHandler = lambda *_args: 0
    for start_byte in range(0, len(payload), 8192):
        if time.monotonic() >= deadline:
            raise _PremiereProbeStopped("premiere_time_limit")
        parser.Parse(payload[start_byte:start_byte + 8192], False)
    parser.Parse(b"", True)
    if time.monotonic() >= deadline:
        raise _PremiereProbeStopped("premiere_time_limit")
    return root_matches and project_found


def _premiere_project(
    extension: str, container: str | None, sample: bytes, complete: bool, deadline: float,
) -> Classification | None:
    if extension in _GZIP_FORMATS or (container is not None and container != "gz"):
        return None
    if container is None and not sample.removeprefix(b"\xef\xbb\xbf").lstrip().startswith(b"<"):
        return None
    fallback = ("gz", "archive") if container == "gz" else ("unknown", "unknown")
    try:
        if not complete:
            raise _PremiereProbeStopped("premiere_input_limit")
        if time.monotonic() >= deadline:
            raise _PremiereProbeStopped("premiere_time_limit")
        if container == "gz":
            limit = min(_PREMIERE_MAX_XML_BYTES, len(sample) * _PREMIERE_MAX_INFLATION_RATIO)
            inflater = zlib.decompressobj(16 + zlib.MAX_WBITS)
            payload = inflater.decompress(sample, limit + 1)
            if len(payload) > limit:
                raise _PremiereProbeStopped("premiere_inflation_limit")
            if not inflater.eof or inflater.unused_data:
                raise _PremiereProbeStopped("premiere_invalid_gzip")
        else:
            payload = sample
        if _is_application_xml(payload, deadline, premiere=True):
            return Classification("prproj", "video_project", ("adobe-premiere-pro",),
                                  "premiere_project_structure", "high", container or "xml")
    except _PremiereProbeStopped as exc:
        reason = str(exc)
    except (expat.ExpatError, zlib.error, LookupError):
        reason = "premiere_invalid_input"
    else:
        reason = "premiere_structure_unconfirmed"
    if extension != "prproj" and container == "gz":
        return None
    return Classification(*fallback, (), reason, "high" if container == "gz" else "unknown", container)


# Automatic runs these bounded probes before resolving generic container signatures.
_APPLICATION_PROBES = (
    ApplicationProbe("illustrator-pdf", "2", frozenset({"ai"}), frozenset({"pdf"}), _illustrator_pdf),
    ApplicationProbe("premiere-project", "2", frozenset({"prproj"}), frozenset({"gz"}), _premiere_project),
)
_PROBE_EXTENSIONS = frozenset().union(*(probe.extensions for probe in _APPLICATION_PROBES))
if (
    len({probe.adapter_id for probe in _APPLICATION_PROBES}) != len(_APPLICATION_PROBES)
    or sum(len(probe.extensions) for probe in _APPLICATION_PROBES)
    != len(_PROBE_EXTENSIONS)
    or sum(len(probe.containers) for probe in _APPLICATION_PROBES)
    != len(set().union(*(probe.containers for probe in _APPLICATION_PROBES)))
):
    raise ValueError("Application format probes have overlapping claims")


def needs_application_sample(extension: str, header: bytes = b"") -> bool:
    return extension not in _GZIP_FORMATS and (
        extension in _PROBE_EXTENSIONS or header.startswith((_PDF_MAGIC, _GZIP_MAGIC))
    )


def classify_file(
    filename: str, sample: bytes, *, complete: bool = False, timeout_seconds: float | None = None,
) -> Classification:
    extension = file_extension(filename)
    # A ZIP, TIFF, Matroska or gzip signature also fronts several container formats.
    # Extension evidence keeps them separate until an adapter verifies their internals.
    container = observed = _signature(sample)
    if observed is None and extension == "json" and (complete or sample):
        workflow = inspect_workflow(sample, complete=complete)
        if workflow["status"] == "recognized":
            return Classification("json", "workflow", ("comfyui",), "workflow_structure", "high", "json",
                                  "comfyui", WORKFLOW_REVISION, workflow)
        return Classification("json", "data", (), "extension_only", "tentative", None,
                              "comfyui", WORKFLOW_REVISION, workflow)
    if observed is None and extension == "dxf" and re.match(rb"\s*0\s*\r?\n\s*SECTION\s*\r?\n\s*2\s*\r?\n\s*(HEADER|ENTITIES)\b", sample):
        return Classification("dxf", "vector", (), "dxf_section_structure", "high", "dxf", "dxf", "1")
    if observed is None and sample.startswith(b"\0\x01\0\0") and len(sample) >= 12:
        tables = int.from_bytes(sample[4:6], "big")
        if 1 <= tables <= 256 and int.from_bytes(sample[6:8], "big") == (1 << (tables.bit_length() - 1)) * 16:
            return Classification("ttf", "font", (), "sfnt_header", "high", "sfnt", "font", "2")
    if observed is None and extension == "atn" and _action_set_header(sample):
        return Classification("atn", "preset", ("adobe-photoshop",), "action_set_header", "high", None, "photoshop-actions")
    if observed is None and extension == "cube" and _CUBE_SIZE.search(sample):
        return Classification("cube", "lut", (), "lut_size_declaration", "high", None, "cube-lut")
    if observed is None and extension == "drx" and complete and len(sample) <= _APPLICATION_PROBE_BYTES:
        try:
            grade = _is_application_xml(sample, time.monotonic() + _PREMIERE_PROBE_SECONDS, premiere=False)
        except (expat.ExpatError, LookupError, _PremiereProbeStopped):
            grade = False
        if grade:
            return Classification("drx", "preset", ("davinci-resolve",), "resolve_grade_structure", "high", "xml", "resolve-grade")
    for probe in _APPLICATION_PROBES:
        if extension in probe.extensions or observed in probe.containers:
            deadline = time.monotonic() + min(timeout_seconds or _PREMIERE_PROBE_SECONDS, _PREMIERE_PROBE_SECONDS)
            match = probe.inspect(
                extension, observed, sample[:_APPLICATION_PROBE_BYTES],
                complete and len(sample) <= _APPLICATION_PROBE_BYTES, deadline,
            )
            if match is not None:
                return replace(match, adapter_id=probe.adapter_id, revision=probe.revision)
    if observed == "zip" and extension in {"pptx", "potx", "docx", "idml", "usdz", "mogrt", "drfx"}:
        observed = None
    elif observed == "tif" and extension in {"tiff", "dng", "cr2", "nef", "arw", "orf", "rw2"}:
        observed = extension
    elif observed == "aiff" and extension == "aif":
        observed = "aif"
    elif observed == "mkv" and extension == "webm":
        observed = "webm"
    elif observed == "gz" and extension in _GZIP_FORMATS:
        observed = extension
    elif observed == "jpg" and extension == "jpeg":
        observed = "jpeg"
    if observed is not None:
        format_info = _FORMATS[observed]
        evidence = "signature" if observed == extension else "signature_overrides_extension"
        if observed == "gif":
            return Classification("gif", "image", (), evidence, "high", "gif", "gif", "2")
        return Classification(observed, format_info.kind, format_info.applications, evidence, "high", container)
    if extension in _FORMATS:
        info = _FORMATS[extension]
        return Classification(extension, info.kind, info.applications, "extension_only", "tentative", container)
    return Classification("unknown", "unknown", (), "unrecognized_format", "unknown")


def software_extension(filename: str) -> bool:
    info = _FORMATS.get(file_extension(filename))
    return info is not None and info.kind == "software"


_CUBE_SIZE = re.compile(rb"^LUT_(?:1D|3D)_SIZE[ \t]+(?:[2-9]|[1-9][0-9]{1,3})[ \t]*(?:\r?$|#)", re.MULTILINE)


def _action_set_header(sample: bytes) -> bool:
    if len(sample) < 16 or sample[:4] != b"\0\0\0\x10":
        return False
    name_length = int.from_bytes(sample[4:8], "big")
    end = 8 + name_length * 2
    if not 1 <= name_length <= 128 or end + 4 > len(sample):
        return False
    try:
        name = sample[8:end].decode("utf-16-be").rstrip("\x00")
    except UnicodeDecodeError:
        return False
    return bool(name) and name.isprintable() and 1 <= int.from_bytes(sample[end:end + 4], "big") <= 4096


_IMAGE_EXTS = frozenset({"jpg", "jpeg", "png", "gif", "webp", "bmp", "tif", "tiff", "heic", "heif", "avif"})
_CAMERA_EXIF_KEYS = frozenset({"make", "model", "lens", "iso", "exposure_seconds", "f_number", "focal_length_mm"})

_FOLDER_CATEGORY_HINTS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("textures", ("texture", "textures", "pbr", "hdri", "hdris", "skybox", "skyboxes", "surface", "surfaces", "masks", "decals")),
    ("brushes-presets", ("brush", "brushes", "pattern", "patterns", "patern", "paterns", "preset", "presets", "lr presets", "action", "actions", "lut", "luts", "style layers", "swatches")),
    ("motion-video", ("video", "videos", "footage", "(footage)", "after effects", "after effects templates", "motion", "videohive", "videohive templates", "logo reveals", "pre-rendered", "particles", "transitions", "lower thirds")),
    ("fonts", ("font", "fonts", "typeface", "typefaces", "typography")),
    ("audio", ("audio", "sound", "sounds", "sfx", "music", "foley", "ambience")),
    ("3d-models", ("3d", "3d models", "models", "meshes", "blender", "cinema4d", "c4d", "maya", "fbx", "obj")),
    ("documents-templates", ("keynote", "powerpoint", "power point", "power point templates", "presentations", "slides", "resume", "resumes", "cv", "documents", "docs", "manuals", "help")),
    ("photography", ("photo", "photos", "stock photos", "photography", "dcim", "camera", "shoots", "portraits", "raw")),
    ("graphics", ("logo", "logos", "icon", "icons", "element", "elements", "avatar", "avatars", "vector", "vectors", "graphic", "graphics", "branding", "mockup", "mockups", "illustration", "illustrations", "badges", "ribbons", "banners", "stickers", "ui", "gui", "social icons", "creative market")),
)

_FILENAME_TEXTURE_RE = re.compile(
    r"(?:^|[_\s.-])(?:albedo|basecolor|diffuse|normal|nrm|roughness|rough|metallic|metalness|ao|ambientocclusion|height|bump|displacement|disp|specular|spec|emissive|opacity|mask|skybox|hdri|seamless|tileable)(?:$|[_\s.-]|\d)",
    re.IGNORECASE,
)
_FILENAME_BRUSH_RE = re.compile(
    r"(?:^|[_\s.-])(?:brush|brushes|pattern|patterns|patern|swirl|stroke|preset|lut|swatch)(?:$|[_\s.-]|\d)",
    re.IGNORECASE,
)
_FILENAME_MOTION_RE = re.compile(
    r"(?:^|[_\s.-])(?:radiowaves|particle|particles|bokeh|flare|lensflare|transition|reveal|vfx|explosion|shockwave|smoke|spark|sparks|glitch|overlay)(?:$|[_\s.-]|\d)",
    re.IGNORECASE,
)
_FILENAME_GRAPHIC_RE = re.compile(
    r"(?:^|[_\s.-])(?:logo|icon|avatar|badge|ribbon|banner|mockup|sticker|silhouette|vector|emblem|stamp|crest|divider|ornament|wreath|frame|border)(?:$|[_\s.-]|\d)",
    re.IGNORECASE,
)
_FILENAME_CAMERA_RE = re.compile(
    r"^(?:IMG|DSC|DSCN|DSCF|PXL|DJI|GOPR|MVI|SAM|NIK|CAN|SONY)[_-]?\d{3,}",
    re.IGNORECASE,
)
_RAW_CAMERA_EXTS = frozenset({"cr2", "cr3", "nef", "arw", "dng", "raf", "orf", "rw2", "pef", "srw"})


def _match_folder_category(parts: list[str]) -> str | None:
    """Match folder path segments (innermost to outermost) against creative category hints."""
    for seg in reversed(parts):
        low = seg.casefold().strip()
        if not low:
            continue
        for cat_slug, keywords in _FOLDER_CATEGORY_HINTS:
            if low in keywords:
                return cat_slug
        # Secondary substring match for descriptive pack folders (e.g. "Urban Jungle Pattern", "Swirls & Strokes Brushes Set")
        for cat_slug, keywords in _FOLDER_CATEGORY_HINTS:
            if any(len(kw) >= 5 and kw in low for kw in keywords):
                return cat_slug
    return None


def infer_creative_category(
    relative_path: str,
    kind: str,
    fmt: str,
    *,
    photo_meta: dict[str, Any] | None = None,
) -> tuple[str, str | None]:
    """Infer a meaningful creative category and optional subcategory from format, traits, filename, and folder."""
    parts = [p for p in relative_path.replace("\\", "/").split("/") if p]
    folder_parts = parts[:-1]
    stem = PurePosixPath(parts[-1]).stem if parts else ""
    subcat = folder_parts[0] if folder_parts else None
    folder_hint = _match_folder_category(folder_parts)

    # 1. Non-ambiguous formats always map cleanly regardless of folder organization.
    if kind == "font":
        return "fonts", subcat
    if kind == "audio":
        return "audio", subcat
    if kind in ("video", "video_project", "motion_project", "image_sequence"):
        return "motion-video", subcat
    if kind == "template":
        return ("motion-video" if fmt == "mogrt" else "documents-templates"), subcat
    if kind in ("vector", "design_document"):
        return (folder_hint if folder_hint in ("brushes-presets", "documents-templates", "textures") else "graphics"), subcat
    if kind == "model":
        return "3d-models", subcat
    if kind == "texture":
        return "textures", subcat
    if kind == "material_project":
        return "materials", subcat
    if kind in ("preset", "lut"):
        return "brushes-presets", subcat
    if kind == "document":
        return (folder_hint if folder_hint in ("graphics", "motion-video") else "documents-templates"), subcat
    if kind in ("unreal_project", "unreal_content", "unity_project", "godot_project"):
        return (folder_hint if folder_hint and folder_hint != "miscellaneous" else "complete-projects"), subcat
    if kind == "camera_original" or kind == "photo_sidecar" or fmt in _RAW_CAMERA_EXTS:
        return "photography", subcat

    # 2. Raster images (PNG/JPG/WEBP/TIFF/BMP): distinguish real photos from design graphics/textures/VFX.
    if kind in ("image", "photo") or fmt in _IMAGE_EXTS:
        # Folder context (Textures/, Brushes/, Paterns/, Video/, Elements/, Stock Photos/, etc.)
        if folder_hint is not None:
            return folder_hint, subcat
        # Filename signals (works even in a completely flat, unorganized folder)
        if _FILENAME_TEXTURE_RE.search(stem):
            return "textures", subcat
        if _FILENAME_BRUSH_RE.search(stem):
            return "brushes-presets", subcat
        if _FILENAME_MOTION_RE.search(stem):
            return "motion-video", subcat
        if _FILENAME_GRAPHIC_RE.search(stem):
            return "graphics", subcat
        # Genuine camera EXIF (Make/Model/Lens/ISO/Exposure/Aperture/FocalLength) or camera roll filename -> Photography
        if isinstance(photo_meta, dict) and any(photo_meta.get(k) is not None for k in _CAMERA_EXIF_KEYS):
            return "photography", subcat
        if fmt in ("jpg", "jpeg", "heic", "heif") and _FILENAME_CAMERA_RE.match(stem):
            return "photography", subcat
        # Default raster images without camera EXIF to Graphics & Vectors rather than Photography
        return "graphics", subcat

    # 3. Archives & unknown formats inherit folder context when available
    if folder_hint is not None:
        return folder_hint, subcat
    return "miscellaneous", subcat
