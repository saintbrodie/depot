"""Deterministic L1 classification for independently usable creative files."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import PurePosixPath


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


# Application names describe typical consumers, with the evidence kept alongside them.
_FAMILIES = (
    ("image", "jpg jpeg png webp bmp tif tiff heic heif avif", ()),
    ("camera_original", "cr2 cr3 nef arw dng raf orf rw2", ()),
    ("sidecar", "xmp", ("adobe-lightroom", "adobe-photoshop")),
    ("archive", "zip 7z rar tar gz tgz tar.gz", ()),
    ("unreal_project", "uproject uplugin", ("unreal",)),
    ("unreal_content", "uasset umap", ("unreal",)),
    ("unity_project", "unitypackage unity prefab", ("unity",)),
    ("model", "blend", ("blender",)),
    ("model", "fbx obj mtl gltf glb usd usda usdc usdz abc stl", ("blender", "maya")),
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
    ("font", "otf ttf ttc woff woff2", ()),
    ("lut", "cube 3dl look", ()),
    ("preset", "ffx", ("adobe-after-effects",)),
    ("preset", "atn abr asl", ("adobe-photoshop",)),
    ("document", "ppt pptx", ("powerpoint",)),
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


def file_extension(filename: str) -> str:
    lower = filename.casefold()
    return "tar.gz" if lower.endswith(".tar.gz") else PurePosixPath(lower).suffix.removeprefix(".")


def _workflow_json(sample: bytes) -> bool:
    try:
        value = json.loads(sample)
    except (ValueError, UnicodeError, RecursionError):
        return False
    if not isinstance(value, dict) or not value:
        return False
    nodes = value.get("nodes")
    if isinstance(nodes, list) and nodes and isinstance(value.get("links"), list):
        return all(
            isinstance(node, dict) and isinstance(node.get("id"), (int, str))
            and isinstance(node.get("type"), str) and bool(node["type"])
            for node in nodes
        )
    return all(
        key.isdecimal() and isinstance(node, dict)
        and isinstance(node.get("class_type"), str) and isinstance(node.get("inputs"), dict)
        for key, node in value.items()
    )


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
        (b"\x89PNG\r\n\x1a\n", "png"), (b"\xff\xd8\xff", "jpg"), (b"%PDF-", "pdf"),
        (b"\x37\x7a\xbc\xaf\x27\x1c", "7z"), (b"Rar!\x1a\x07", "rar"),
        (b"PK\x03\x04", "zip"), (b"PK\x05\x06", "zip"), (b"BLENDER", "blend"),
        (b"glTF", "glb"), (b"#usda ", "usda"), (b"PXR-USDC", "usdc"),
        (b"Kaydara FBX Binary  \x00", "fbx"), (b"#?RADIANCE", "hdr"),
        (b"OTTO", "otf"), (b"wOFF", "woff"), (b"wOF2", "woff2"), (b"ttcf", "ttc"),
        (b"fLaC", "flac"), (b"OggS", "ogg"), (b"ID3", "mp3"),
        (b"\x1a\x45\xdf\xa3", "mkv"), (b"\x1f\x8b", "gz"),
        (b"DDS ", "dds"), (b"\x76\x2f\x31\x01", "exr"),
    )
    return next((format_name for header, format_name in signatures if sample.startswith(header)), None)


def classify_file(filename: str, sample: bytes, *, complete: bool = False) -> Classification:
    extension = file_extension(filename)
    if extension == "json" and complete and _workflow_json(sample):
        return Classification("json", "workflow", ("comfyui",), "workflow_structure", "high")

    # A ZIP, TIFF, Matroska or gzip signature also fronts several container formats.
    # Extension evidence keeps them separate until an adapter verifies their internals.
    observed = _signature(sample)
    if observed == "zip" and extension in {"pptx", "potx", "docx", "idml", "usdz", "mogrt", "drfx"}:
        observed = None
    elif observed == "tif" and extension in {"tiff", "dng", "cr2", "nef", "arw", "orf", "rw2"}:
        observed = extension
    elif observed == "aiff" and extension == "aif":
        observed = "aif"
    elif observed == "mkv" and extension == "webm":
        observed = "webm"
    elif observed == "gz" and extension in {"tar.gz", "tgz", "unitypackage"}:
        observed = extension
    elif observed == "jpg" and extension == "jpeg":
        observed = "jpeg"
    if observed is not None:
        format_info = _FORMATS[observed]
        evidence = "signature" if observed == extension else "signature_overrides_extension"
        return Classification(observed, format_info.kind, format_info.applications, evidence, "high")
    if extension in _FORMATS:
        info = _FORMATS[extension]
        return Classification(extension, info.kind, info.applications, "extension_only", "tentative")
    return Classification("unknown", "unknown", (), "unrecognized_format", "unknown")


def software_extension(filename: str) -> bool:
    info = _FORMATS.get(file_extension(filename))
    return info is not None and info.kind == "software"
