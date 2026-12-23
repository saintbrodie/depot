"""Synthetic photography inputs exercising discovery and private preview generation."""

import io
import os
import struct
from pathlib import Path

import pytest
from PIL import Image, TiffImagePlugin

from app.services.handler_contracts import (
    DiscoveryRequest, ProbeRequest, ReadOnlyLibrary, ResourceLimits, ScanStatus, SourceRef,
)
from app.services.photography import PhotographyHandler, render_photo_preview


def write_jpeg(path: Path, *, orientation: int = 1, camera: str = "Fixture Camera", color="darkred") -> None:
    exif = Image.Exif()
    exif[271] = "Depot Test"
    exif[272] = camera
    exif[274] = orientation
    exif[34853] = {
        1: "N",
        2: tuple(TiffImagePlugin.IFDRational(i) for i in (41, 45, 0)),
    }
    exif[34665] = {
        36867: "2024:08:05 13:14:15",
        36881: "+02:00",
        33434: TiffImagePlugin.IFDRational(1, 250),
        33437: TiffImagePlugin.IFDRational(28, 10),
        37386: TiffImagePlugin.IFDRational(50),
        34855: 400,
        40961: 1,
        42036: "Fixture 50mm",
    }
    with Image.new("RGB", (60, 40), color) as image:
        image.save(path, exif=exif)


def write_bayer_dng(path: Path) -> None:
    """Generate a DNG with a uint16 Bayer sensor mosaic and a rendered JPEG IFD.

    The RAW IFD is an uncompressed CFA image with RGGB layout, DNG version and
    camera calibration tags. The JPEG IFD is a distinct 8 by 6 reduced image.
    Neither the sensor samples nor the RGB preview originate from a photograph.
    """
    def bytes_and_count(kind, values):
        if kind in (1, 2):
            return values, len(values)
        if kind == 3:
            return struct.pack(f"<{len(values)}H", *values), len(values)
        if kind == 4:
            return struct.pack(f"<{len(values)}I", *values), len(values)
        if kind in {5, 10}:
            return struct.pack("<" + ("ii" if kind == 10 else "II") * len(values),
                               *(part for pair in values for part in pair)), len(values)
        raise ValueError("Unexpected fixture TIFF field type")

    def ifd_size(tags):
        return 2 + 12 * len(tags) + 4

    def encode_ifd(tags, next_ifd, extras):
        blob = bytearray(struct.pack("<H", len(tags)))
        for tag, (kind, values) in sorted(tags.items()):
            packed, count = bytes_and_count(kind, values)
            if len(packed) <= 4:
                field = packed.ljust(4, b"\0")
            else:
                field = struct.pack("<I", payload_offset + len(extras))
                extras.extend(packed)
                if len(extras) % 2:
                    extras.append(0)
            blob.extend(struct.pack("<HHI4s", tag, kind, count, field))
        blob.extend(struct.pack("<I", next_ifd))
        return blob

    width, height = 16, 12
    pixels = struct.pack(f"<{width * height}H", *(2048 if i % 2 else 1024 for i in range(width * height)))
    jpeg = io.BytesIO()
    with Image.new("RGB", (8, 6), "darkred") as image:
        image.save(jpeg, format="JPEG")
    preview_bytes = jpeg.getvalue()
    raw_ifd = {
        254: (4, (0,)), 256: (4, (width,)), 257: (4, (height,)), 258: (3, (16,)),
        259: (3, (1,)), 262: (3, (32803,)), 271: (2, b"Depot Test\0"), 272: (2, b"Fixture Camera\0"),
        273: (4, (0,)), 274: (3, (6,)), 277: (3, (1,)), 278: (4, (height,)), 279: (4, (len(pixels),)),
        284: (3, (1,)), 33421: (3, (2, 2)), 33422: (1, b"\x00\x01\x01\x02"), 34665: (4, (0,)),
        50706: (1, b"\x01\x04\x00\x00"), 50707: (1, b"\x01\x01\x00\x00"),
        50708: (2, b"Depot Synthetic Fixture Camera\0"), 50710: (1, b"\x00\x01\x02"),
        50711: (3, (1,)), 50714: (4, (64,)), 50717: (4, (4095,)),
        50721: (10, ((1, 1), (0, 1), (0, 1), (0, 1), (1, 1), (0, 1), (0, 1), (0, 1), (1, 1))),
        50728: (5, ((1, 1), (1, 1), (1, 1))), 50778: (3, (21,)),
    }
    preview_ifd = {
        254: (4, (1,)), 256: (4, (8,)), 257: (4, (6,)), 259: (3, (6,)), 262: (3, (6,)),
        513: (4, (0,)), 514: (4, (len(preview_bytes),)),
    }
    exif_ifd = {
        33434: (5, ((1, 250),)), 33437: (5, ((28, 10),)), 34855: (3, (400,)),
        36867: (2, b"2024:08:05 13:14:15\0"), 36881: (2, b"+02:00\0"), 42036: (2, b"Fixture 50mm\0"),
    }
    preview_ifd_offset = 8 + ifd_size(raw_ifd)
    exif_ifd_offset = preview_ifd_offset + ifd_size(preview_ifd)
    payload_offset = exif_ifd_offset + ifd_size(exif_ifd)
    raw_ifd[34665] = (4, (exif_ifd_offset,))
    payload = bytearray()
    for tags in (raw_ifd, preview_ifd, exif_ifd):
        encode_ifd(tags, 0, payload)
    raw_ifd[273] = (4, (payload_offset + len(payload),))
    preview_ifd[513] = (4, (payload_offset + len(payload) + len(pixels),))
    payload.clear()
    image_file = b"II" + struct.pack("<HI", 42, 8)
    image_file += encode_ifd(raw_ifd, preview_ifd_offset, payload)
    image_file += encode_ifd(preview_ifd, 0, payload)
    image_file += encode_ifd(exif_ifd, 0, payload)
    path.write_bytes(image_file + payload + pixels + preview_bytes)


def _snapshot(root: Path):
    return {
        path.relative_to(root).as_posix(): (path.stat().st_mtime_ns, path.read_bytes())
        for path in root.rglob("*") if path.is_file()
    }


def write_sidecar(path: Path, *, original: str = "Garden.DNG", lens: str = "50mm") -> None:
    path.write_text(
        '<x:xmpmeta xmlns:x="adobe:ns:meta/" xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#" '
        'xmlns:aux="http://ns.adobe.com/exif/1.0/aux/" xmlns:exif="http://ns.adobe.com/exif/1.0/" '
        'xmlns:mm="http://ns.adobe.com/xap/1.0/mm/">'
        f'<rdf:RDF><rdf:Description aux:Lens="{lens}" mm:PreservedFileName="{original}" '
        'exif:GPSLatitude="41,45N"><exif:ISOSpeedRatings><rdf:Seq><rdf:li>800</rdf:li></rdf:Seq>'
        '</exif:ISOSpeedRatings></rdf:Description></rdf:RDF></x:xmpmeta>',
        encoding="utf-8",
    )


def test_catalog_photos_and_supported_dng_preview_without_source_writes(tmp_path: Path):
    source = tmp_path / "source"
    source.mkdir()
    write_jpeg(source / "Garden.JPG", orientation=6)
    write_bayer_dng(source / "Garden.DNG")
    for i in range(23):
        with Image.new("RGB", (20, 15)) as picture:
            picture.save(source / f"Still{i:02d}.png")
    write_sidecar(source / "Garden.xmp")
    before = _snapshot(source)
    handler = PhotographyHandler()
    reader = ReadOnlyLibrary("source", source)
    observation = handler.discover(reader, DiscoveryRequest())
    assert observation.coverage.can_reconcile
    assert len(observation.assets) == 26
    by_name = {item.relative_path: item for item in observation.assets}
    jpeg = by_name["Garden.JPG"].technical_metadata["photography"]
    assert (jpeg["width"], jpeg["height"], jpeg["orientation"], jpeg["iso"]) == (60, 40, 6, 400)
    assert jpeg["capture_time"] == "2024-08-05T13:14:15"
    assert jpeg["capture_timezone"] == "+02:00"
    assert jpeg["color_space"] == "sRGB"
    assert jpeg["lens"] == "Fixture 50mm"
    assert jpeg["exposure_seconds"] == pytest.approx(1 / 250)
    raw = by_name["Garden.DNG"].technical_metadata["photography"]
    assert (raw["width"], raw["height"], raw["orientation"]) == (16, 12, 6)
    assert raw["preview_origin"] == "embedded"
    assert raw["make"] == jpeg["make"]
    assert raw["provenance"]["capture_time"]["source"] == "RAW TIFF metadata"
    assert not any("gps" in field.lower() for field in jpeg)
    assert not any("gps" in field.lower() for field in by_name["Garden.xmp"].technical_metadata["photography"])
    assert by_name["Garden.xmp"].technical_metadata["photography"]["iso"] == 800

    cache = tmp_path / "cache"
    assert render_photo_preview(source / "Garden.JPG", cache / "jpeg.webp") == (40, 60)
    assert render_photo_preview(source / "Garden.DNG", cache / "raw.webp") == (6, 8)
    for image_file in cache.iterdir():
        with Image.open(image_file) as preview:
            assert preview.format == "WEBP"
            assert not preview.getexif()
            assert "xmp" not in preview.info
            assert "icc_profile" not in preview.info
    assert _snapshot(source) == before

    grouped = handler.group(observation.assets)
    by_role = {relationship.role: relationship for relationship in grouped.relationships}
    assert by_role["camera_jpeg"].parent_key == "Garden.DNG"
    assert by_role["camera_jpeg"].child_key == "Garden.JPG"
    assert by_role["camera_jpeg"].decision == "accepted"
    assert by_role["sidecar"].parent_key == "Garden.DNG"
    assert by_role["sidecar"].child_key == "Garden.xmp"


def test_finished_edits_with_explicit_evidence_and_ambiguous_suggestions(tmp_path: Path):
    write_bayer_dng(tmp_path / "Garden.DNG")
    write_jpeg(tmp_path / "Garden.JPG")
    write_jpeg(tmp_path / "Garden-Edited.jpg")
    write_jpeg(tmp_path / "Garden-final.jpg")
    write_sidecar(tmp_path / "Garden-Edited.jpg.xmp")
    other = tmp_path / "Other"
    other.mkdir()
    write_jpeg(other / "Garden.JPG")
    handler = PhotographyHandler()
    reader = ReadOnlyLibrary("source", tmp_path)
    observation = handler.discover(reader, DiscoveryRequest())
    relationships = handler.group(observation.assets).relationships
    states = {(edge.child_key, edge.role): (edge.parent_key, edge.decision) for edge in relationships}
    assert states[("Garden-Edited.jpg", "finished_edit")] == ("Garden.DNG", "accepted")
    assert states[("Garden-final.jpg", "finished_edit")] == ("Garden.DNG", "suggested")
    assert all("Other/" not in edge.child_key for edge in relationships)
    before = next(edge for edge in relationships if edge.child_key == "Garden-Edited.jpg" and edge.role == "finished_edit")
    write_sidecar(tmp_path / "Garden-Edited.jpg.xmp", lens="70mm")
    updated = handler.discover(reader, DiscoveryRequest())
    after = next(edge for edge in handler.group(updated.assets).relationships
                 if edge.child_key == "Garden-Edited.jpg" and edge.role == "finished_edit")
    assert after.revision != before.revision
    assert {a.relative_path: a.content_fingerprint for a in updated.assets if not a.relative_path.endswith(".xmp")} == {
        a.relative_path: a.content_fingerprint for a in observation.assets if not a.relative_path.endswith(".xmp")
    }


def test_unsupported_raw_and_conflicting_capture_metadata_stay_visible(tmp_path: Path):
    write_bayer_dng(tmp_path / "Different.DNG")
    write_jpeg(tmp_path / "Different.jpg", camera="Different Model")
    (tmp_path / "Pending.CR3").write_bytes(b"unavailable test RAW")
    write_jpeg(tmp_path / "Pending.jpg")
    handler = PhotographyHandler()
    reader = ReadOnlyLibrary("source", tmp_path)
    observed = handler.discover(reader, DiscoveryRequest())
    assert len(observed.assets) == 4
    fallback = next(asset for asset in observed.assets if asset.relative_path == "Pending.CR3")
    assert fallback.technical_metadata["photography"]["preview_status"] == "decoder_unavailable"
    assert fallback.previews == []
    links = handler.group(observed.assets).relationships
    assert [(link.parent_key, link.child_key, link.decision) for link in links] == [
        ("Pending.CR3", "Pending.jpg", "suggested"),
    ]
    assert handler.probe(ProbeRequest("Pending.CR3")).capabilities.catalog.available
    assert handler.probe(ProbeRequest("Pending.CR3")).capabilities.preview.state == "tool_missing"


def test_photo_source_revision_and_thumbnail_limits(tmp_path: Path):
    source = tmp_path / "source"
    source.mkdir()
    cache = tmp_path / "cache"
    path = source / "Replace.jpg"
    write_jpeg(path, color="red")
    handler = PhotographyHandler()
    reader = ReadOnlyLibrary("source", source)
    first = handler.discover(reader, DiscoveryRequest()).assets[0]
    assert render_photo_preview(path, cache / "before.webp") == (60, 40)
    old_stat = path.stat()
    write_jpeg(path, color="blue")
    os.utime(path, ns=(old_stat.st_atime_ns, old_stat.st_mtime_ns))
    second = handler.discover(reader, DiscoveryRequest()).assets[0]
    assert first.relative_path == second.relative_path
    assert first.content_fingerprint != second.content_fingerprint
    assert render_photo_preview(path, cache / "after.webp") == (60, 40)
    assert (cache / "before.webp").read_bytes() != (cache / "after.webp").read_bytes()
    assert render_photo_preview(path, cache / "oversize.webp", limits=ResourceLimits(max_pixels=100)) is None
    assert render_photo_preview(path, cache / "too-many-bytes.webp", limits=ResourceLimits(max_output_bytes=10)) is None
    assert not (cache / "oversize.webp").exists()
    assert not (cache / "too-many-bytes.webp").exists()
    with pytest.raises(ValueError, match="separate WebP cache"):
        render_photo_preview(path, source / "bad.webp")
    result = handler.inspect(reader, SourceRef("source", "Replace.jpg", second.content_fingerprint), frozenset({"lens"}))
    assert set(result.fields) == {"lens"}


def test_xmp_declarations_and_foreign_references_are_inert(tmp_path: Path):
    source = tmp_path / "scope"
    source.mkdir()
    (source / "bad.xmp").write_text(
        '<!DOCTYPE x [<!ENTITY test SYSTEM "file:///unapproved">]><x>&test;</x>', encoding="utf-8",
    )
    write_sidecar(source / "foreign.xmp", original="../outside.DNG")
    write_bayer_dng(tmp_path / "outside.DNG")
    handler = PhotographyHandler()
    scope = ReadOnlyLibrary("source", source)
    observation = handler.discover(scope, DiscoveryRequest())
    assert len(observation.assets) == 2
    bad, foreign = [asset.technical_metadata["photography"] for asset in observation.assets]
    assert bad["metadata_status"] == "invalid_or_unsupported"
    assert "original_filename" not in foreign
    assert handler.group(observation.assets).relationships == ()
    assert handler.discover(scope, DiscoveryRequest(cancelled=lambda: True)).coverage.status == ScanStatus.CANCELLED


def test_mixed_scan_skips_package_covers_and_limits_do_not_prove_absence(tmp_path: Path):
    package = tmp_path / "Pack"
    package.mkdir()
    write_jpeg(package / "Cover.jpg")
    write_jpeg(tmp_path / "Independent.jpg")
    reader = ReadOnlyLibrary("mixed", tmp_path)
    handler = PhotographyHandler(excluded_packages=("Pack",))
    result = handler.discover(reader, DiscoveryRequest())
    assert [asset.relative_path for asset in result.assets] == ["Independent.jpg"]
    assert result.coverage.covers("Independent.jpg")
    assert not result.coverage.covers("Pack/Cover.jpg")
    limited = handler.discover(reader, DiscoveryRequest(limits=ResourceLimits(max_entries=1)))
    assert limited.coverage.status == ScanStatus.PARTIAL
    assert not limited.coverage.covers("Independent.jpg")
    cursored = handler.discover(reader, DiscoveryRequest(cursor="unhandled-resume"))
    assert not cursored.coverage.can_reconcile
    assert cursored.coverage.next_cursor == "unhandled-resume"


@pytest.mark.parametrize("extension,format", [
    ("png", "PNG"), ("jpg", "JPEG"), ("webp", "WEBP"), ("tiff", "TIFF"), ("bmp", "BMP"),
])
def test_finished_formats_render_bounded_previews(tmp_path: Path, extension: str, format: str):
    sources = tmp_path / "images"
    sources.mkdir()
    path = sources / f"Wide.{extension}"
    with Image.new("RGB", (1500, 100), "yellow") as photo:
        photo.save(path, format=format)
    result = PhotographyHandler().discover(ReadOnlyLibrary("photos", sources), DiscoveryRequest())
    assert result.assets[0].package_format == extension
    assert render_photo_preview(path, tmp_path / "cache" / "photo.webp") == (1200, 80)
