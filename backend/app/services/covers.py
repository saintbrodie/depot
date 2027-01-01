"""Local cover artwork and selection for physical assets."""

from __future__ import annotations

import io
import json
import re
import zipfile
from pathlib import Path, PurePosixPath
from uuid import uuid4

from PIL import Image, ImageOps, UnidentifiedImageError

from app.config import get_settings
from app.core.path_guard import safe_resolve_under_root
from app.models.asset import Asset, AssetPreview

COVER_OVERRIDE_KEY = "cover_preview_override"
MAX_ARTWORK_BYTES = 12 * 1024 * 1024
_IMAGE_FORMATS = ("JPEG", "PNG", "WEBP")
_ARTWORK_NAME = re.compile(r"(?:^|[\W_])(?:covers?|previews?|thumbnails?|screenshots?|gallery|showcase|banner)(?:[\W_]|\d|$)")


class CoverImageError(ValueError):
    pass


def cover_override(asset: Asset) -> str | None:
    return json.loads(asset.technical_metadata_json or "{}").get(COVER_OVERRIDE_KEY)


def cover_image(asset: Asset, previews: list[AssetPreview]) -> AssetPreview | None:
    override = cover_override(asset)
    images = [preview for preview in previews if preview.media_type == "image"]
    selected = next((preview for preview in images if preview.id == override), None)
    if selected is not None:
        return selected
    automatic = [preview for preview in images if preview.origin != "uploaded_cover"]
    return next((preview for preview in automatic if preview.is_primary), next(iter(automatic), None))


def gallery_order(asset: Asset, previews: list[AssetPreview]) -> list[AssetPreview]:
    override = cover_override(asset)
    return sorted(previews, key=lambda preview: (
        preview.id != override, not preview.is_primary, preview.media_type != "image", preview.sort_order,
    ))


def artwork_from_zip(path: Path) -> bytes | None:
    """Pick a substantial, explicitly named cover or screenshot without unpacking the archive."""
    with zipfile.ZipFile(path) as archive:
        candidates = []
        for member in archive.infolist():
            name = PurePosixPath(member.filename.replace("\\", "/").lower())
            if (
                member.is_dir() or not 2048 <= member.file_size <= MAX_ARTWORK_BYTES
                or name.suffix not in (".png", ".jpg", ".jpeg", ".webp")
                or set(name.parts) & {"textures", "materials", "icons", "__macosx"}
                or not _ARTWORK_NAME.search(name.as_posix())
            ):
                continue
            candidates.append(member)
        largest = 0
        best = None
        for member in sorted(candidates, key=lambda candidate: -candidate.file_size)[:8]:
            try:
                with archive.open(member) as source:
                    raw = source.read(MAX_ARTWORK_BYTES + 1)
                with Image.open(io.BytesIO(raw), formats=_IMAGE_FORMATS) as image:
                    width, height = image.size
                    area = width * height
                    if width >= 640 and height >= 360 and largest < area <= 32_000_000 and not getattr(image, "is_animated", False):
                        image.load()
                        best = raw
                        largest = area
            except (OSError, RuntimeError, Image.DecompressionBombError, zipfile.BadZipFile):
                continue
        return best


def cache_cover_artwork(asset: Asset, raw: bytes, *, origin: str, source_revision: str = "") -> AssetPreview:
    if len(raw) > MAX_ARTWORK_BYTES:
        raise CoverImageError("Cover images must be 12 MB or smaller")
    try:
        with Image.open(io.BytesIO(raw), formats=_IMAGE_FORMATS) as original:
            if min(original.size) < 64 or original.width * original.height > 32_000_000:
                raise CoverImageError("Use an image at least 64 × 64 pixels and under 32 megapixels")
            if getattr(original, "is_animated", False):
                raise CoverImageError("Choose a still image for the cover")
            image = ImageOps.exif_transpose(original)
            image = image.convert("RGBA" if "A" in image.getbands() or "transparency" in image.info else "RGB")
            image.thumbnail((1600, 1600), Image.Resampling.LANCZOS)
            webp = io.BytesIO()
            image.save(webp, format="WEBP", quality=88)
            width, height = image.size
    except (UnidentifiedImageError, OSError, Image.DecompressionBombError) as exc:
        raise CoverImageError("Choose a valid PNG, JPEG, or WebP image") from exc

    preview_id = str(uuid4())
    name = f"{asset.id}/{preview_id}.webp"
    output = cover_cache_path(name)
    output.parent.mkdir(parents=True, exist_ok=True)
    try:
        output.write_bytes(webp.getbuffer())
    except OSError:
        output.unlink(missing_ok=True)
        raise
    return AssetPreview(
        id=preview_id, asset_id=asset.id, media_type="image", origin=origin, cached_filename=name,
        mime_type="image/webp", width=width, height=height, source_revision=source_revision,
        sort_order=max((preview.sort_order for preview in asset.previews), default=-1) + 1,
    )


def cover_cache_path(name: str) -> Path:
    return safe_resolve_under_root(str(get_settings().thumbnails_dir), name)
