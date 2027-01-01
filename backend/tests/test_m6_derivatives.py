"""M6 acceptance tests: video, audio, 3D glTF/GLB, textures/HDRIs, fonts, Blender, design/docs, and worker safety."""

from __future__ import annotations

import base64
import io
import json
import math
import shutil
import struct
import subprocess
import time
import wave
from pathlib import Path
from zipfile import ZipFile

import pytest
from PIL import Image
from sqlalchemy import select

from app.config import get_settings
from app.core.security import create_api_token
from app.models import Asset, AssetPreview, User
from app.models.catalog import CatalogItem
from app.services import media_inspectors
from app.services.derivatives import (
    clean_abandoned_derivative_scratch,
    enforce_derivative_cache_limit,
    generate_asset_derivatives,
)
from app.services.indexer import scan_library


def _login(client, username="admin"):
    pw = "test-admin-pass-123" if username == "admin" else "artist-pass-123"
    assert client.post("/api/auth/login", json={"username": username, "password": pw}).status_code == 200


def _snapshot(root: Path) -> dict[str, tuple[bytes, int]]:
    return {
        p.relative_to(root).as_posix(): (p.read_bytes(), p.stat().st_mtime_ns)
        for p in root.rglob("*") if p.is_file()
    }


def _create_auto_lib(client, root: Path, **options) -> str:
    resp = client.post("/api/libraries", json={
        "name": root.name, "root_path": str(root), "discovery_config": options,
    })
    assert resp.status_code == 201, resp.text
    assert resp.json()["library_type"] == "automatic"
    return resp.json()["id"]


def _write_wav(path: Path, *, duration_s: float = 1.0, sample_rate: int = 16000, channels: int = 2) -> None:
    n_frames = int(duration_s * sample_rate)
    buf = bytearray()
    for i in range(n_frames):
        val = int(12000 * math.sin(2.0 * math.pi * 440.0 * i / sample_rate))
        frame = struct.pack("<h", val) * channels
        buf.extend(frame)
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(channels)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(bytes(buf))


def _write_minimal_mp4(path: Path) -> bool:
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        return False
    res = subprocess.run(
        [
            ffmpeg, "-nostdin", "-v", "error", "-y",
            "-f", "lavfi", "-i", "testsrc=duration=1.2:size=320x240:rate=24",
            "-f", "lavfi", "-i", "sine=frequency=440:duration=1.2:sample_rate=44100",
            "-c:v", "libx264", "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-shortest", str(path),
        ],
        check=False,
        capture_output=True,
        timeout=30,
    )
    return res.returncode == 0 and path.is_file()


def _cube_buffers() -> tuple[dict, bytes]:
    verts = [
        -1.0, -1.0, -1.0,  1.0, -1.0, -1.0,  1.0,  1.0, -1.0, -1.0,  1.0, -1.0,
        -1.0, -1.0,  1.0,  1.0, -1.0,  1.0,  1.0,  1.0,  1.0, -1.0,  1.0,  1.0,
    ]
    idxs = [
        0, 1, 2, 0, 2, 3, 4, 6, 5, 4, 7, 6,
        0, 4, 5, 0, 5, 1, 2, 6, 7, 2, 7, 3,
        0, 3, 7, 0, 7, 4, 1, 5, 6, 1, 6, 2,
    ]
    v_bytes = struct.pack(f"<{len(verts)}f", *verts)
    i_bytes = struct.pack(f"<{len(idxs)}H", *idxs)
    bin_blob = v_bytes + i_bytes
    doc = {
        "asset": {"version": "2.0", "generator": "depot-test"},
        "buffers": [{"byteLength": len(bin_blob)}],
        "bufferViews": [
            {"buffer": 0, "byteOffset": 0, "byteLength": len(v_bytes)},
            {"buffer": 0, "byteOffset": len(v_bytes), "byteLength": len(i_bytes)},
        ],
        "accessors": [
            {"bufferView": 0, "componentType": 5126, "count": 8, "type": "VEC3"},
            {"bufferView": 1, "componentType": 5123, "count": len(idxs), "type": "SCALAR"},
        ],
        "meshes": [{"primitives": [{"attributes": {"POSITION": 0}, "indices": 1}]}],
        "nodes": [{"mesh": 0}],
        "materials": [{"name": "TestMat"}],
    }
    return doc, bin_blob


def _write_glb(path: Path) -> None:
    doc, bin_blob = _cube_buffers()
    json_bytes = json.dumps(doc, separators=(",", ":")).encode("utf-8")
    json_pad = (4 - (len(json_bytes) % 4)) % 4
    json_bytes += b" " * json_pad
    bin_pad = (4 - (len(bin_blob) % 4)) % 4
    bin_blob += b"\x00" * bin_pad
    total_len = 12 + 8 + len(json_bytes) + 8 + len(bin_blob)
    header = struct.pack("<III", 0x46546C67, 2, total_len)
    j_hdr = struct.pack("<II", len(json_bytes), 0x4E4F534A)
    b_hdr = struct.pack("<II", len(bin_blob), 0x004E4942)
    path.write_bytes(header + j_hdr + json_bytes + b_hdr + bin_blob)


def _write_hdr(path: Path, width: int = 16, height: int = 8) -> None:
    header = f"#?RADIANCE\nFORMAT=32-bit_rle_rgbe\n\n-Y {height} +X {width}\n".encode("ascii")
    pixels = bytearray()
    for y in range(height):
        for x in range(width):
            pixels.extend((180, 120 + y * 10, 60 + x * 8, 128))
    path.write_bytes(header + bytes(pixels))


def _write_minimal_psd(path: Path, width: int = 16, height: int = 12) -> None:
    # Minimal valid PSD v1 header, RGB, 8-bit, uncompressed composite image data.
    header = struct.pack(">4sH6sHIIHH", b"8BPS", 1, b"\x00" * 6, 3, height, width, 8, 3)
    color_mode = struct.pack(">I", 0)
    image_resources = struct.pack(">I", 0)
    layer_mask = struct.pack(">I", 0)
    compression = struct.pack(">H", 0)
    plane_len = width * height
    r = bytes([220] * plane_len)
    g = bytes([110] * plane_len)
    b = bytes([60] * plane_len)
    path.write_bytes(header + color_mode + image_resources + layer_mask + compression + r + g + b)


def _write_ooxml_pptx(path: Path, *, with_macro: bool = False) -> None:
    with ZipFile(path, "w") as zf:
        zf.writestr(
            "docProps/core.xml",
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<cp:coreProperties xmlns:cp="http://schemas.openxmlformats.org/package/2006/metadata/core-properties" '
            'xmlns:dc="http://purl.org/dc/elements/1.1/">'
            '<dc:title>Synthetic Pitch Deck</dc:title></cp:coreProperties>',
        )
        zf.writestr(
            "ppt/slides/slide1.xml",
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<p:sld xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" '
            'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main">'
            '<p:cSld><p:spTree><p:sp><p:txBody><a:p><a:r><a:t>Hello Slide Alpha</a:t></a:r></a:p></p:txBody></p:sp></p:spTree></p:cSld></p:sld>',
        )
        if with_macro:
            zf.writestr("ppt/vbaProject.bin", b"inert dummy macro bytes")


def _write_ooxml_docx(path: Path) -> None:
    with ZipFile(path, "w") as zf:
        zf.writestr(
            "word/document.xml",
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
            '<w:body><w:p><w:r><w:t>Brand guidelines excerpt text</w:t></w:r></w:p></w:body></w:document>',
        )


def _write_sample_pdf(path: Path, *, javascript: bool = False, encrypted: bool = False) -> None:
    extra = b""
    if javascript:
        extra += b" /OpenAction << /S /JavaScript /JS (app.alert('noop')) >>"
    if encrypted:
        extra += b" /Encrypt 99 0 R"
    body = (
        b"%PDF-1.7\n"
        b"1 0 obj << /Type /Catalog /Pages 2 0 R" + extra + b" >> endobj\n"
        b"2 0 obj << /Type /Pages /Kids [3 0 R] /Count 1 >> endobj\n"
        b"3 0 obj << /Type /Page /Parent 2 0 R /Contents 4 0 R >> endobj\n"
        b"4 0 obj << /Length 28 >> stream\nBT (Synthetic PDF Text) Tj ET\nendstream endobj\n"
        b"5 0 obj << /Title (Studio Brief) >> endobj\n"
        b"%%EOF\n"
    )
    path.write_bytes(body)


def test_reuse_verified_single_source_derivatives(app_client, tmp_path, monkeypatch):
    from app.services import derivatives
    from app.services.source_observations import SourceObservations
    client, factory, _ = app_client
    _login(client)
    root = tmp_path / "Studio"
    root.mkdir()
    source = root / "Tone.wav"
    _write_wav(source)
    library_id = _create_auto_lib(client, root)
    observations = SourceObservations(root, reuse=True)
    monkeypatch.setattr(observations, "revision", lambda path, info: (info.st_ino, info.st_size, info.st_mtime_ns))
    with factory() as db:
        scan_library(db, library_id)
        aid = db.scalar(select(Asset.id).where(Asset.library_id == library_id))
        first = derivatives.generate_asset_derivatives(db, aid, observations=observations)
        assert first["status"] == "completed" and first["outputs"] > 0
        with monkeypatch.context() as patch:
            patch.setattr(derivatives, "inspect_and_render_media", lambda *a, **kw: pytest.fail("Repeated decoder"))
            assert derivatives.generate_asset_derivatives(db, aid, observations=observations)["reused"]
        _write_wav(source, duration_s=0.3)
        changed = derivatives.generate_asset_derivatives(db, aid, observations=observations)
        assert changed["status"] == "completed" and not changed.get("reused")


def test_m61_video_and_audio_derivatives_and_preview_scope(app_client, tmp_path):
    client, factory, _ = app_client
    root = tmp_path / "MediaM61"
    root.mkdir()
    mp4 = root / "Clip.mp4"
    wav = root / "Tone.wav"
    assert _write_minimal_mp4(mp4), "ffmpeg required for M6.1 synthetic video fixture"
    _write_wav(wav, duration_s=1.0, sample_rate=16000, channels=2)
    before = _snapshot(root)

    _login(client)
    lib_id = _create_auto_lib(client, root)
    with factory() as db:
        assert scan_library(db, lib_id, compute_dir_sizes=False)["status"] == "completed"
        assets = {a.original_name: a.id for a in db.scalars(select(Asset).where(Asset.library_id == lib_id))}
        # Default: video proxy opt-in disabled
        res_v = generate_asset_derivatives(db, assets["Clip.mp4"])
        assert res_v["status"] == "completed" and res_v["outputs"] == 2
        # Opt-in video proxy enabled
        res_vp = generate_asset_derivatives(db, assets["Clip.mp4"], include_video_proxy=True)
        assert res_vp["status"] == "completed" and res_vp["outputs"] == 3
        res_a = generate_asset_derivatives(db, assets["Tone.wav"])
        assert res_a["status"] == "completed" and res_a["outputs"] == 2
        artist = db.scalar(select(User).where(User.username == "artist"))
        preview_token, _ = create_api_token(db, artist, "m6-preview-only", ["search", "preview"])

    v_detail = client.get(f"/api/assets/{assets['Clip.mp4']}").json()
    v_meta = v_detail["technical_metadata"]["media"]
    assert v_meta["width"] == 320 and v_meta["height"] == 240
    assert v_meta["video_codec"] == "h264" and v_meta["audio_codec"] == "aac"
    assert 0.9 <= v_meta["duration_seconds"] <= 1.5
    assert v_meta["frame_rate"] == pytest.approx(24.0, abs=0.5)
    v_origins = {p["origin"]: p for p in v_detail["previews"]}
    assert {"derivative_poster", "derivative_contact_sheet", "derivative_proxy"} <= set(v_origins)

    # Verify poster & contact sheet are metadata-free WebP
    for key in ("derivative_poster", "derivative_contact_sheet"):
        resp = client.get(v_origins[key]["url"])
        assert resp.status_code == 200 and resp.headers["content-type"] == "image/webp"
        with Image.open(io.BytesIO(resp.content)) as img:
            assert img.format == "WEBP" and not img.getexif()

    # Preview-only token can fetch MP4 proxy derivative, never original bytes.
    headers = {"Authorization": f"Bearer {preview_token}"}
    assert client.get(v_origins["derivative_proxy"]["url"], headers=headers).status_code == 200
    assert client.get(f"/api/downloads/assets/{assets['Clip.mp4']}", headers=headers).status_code == 403

    a_detail = client.get(f"/api/assets/{assets['Tone.wav']}").json()
    a_meta = a_detail["technical_metadata"]["media"]
    assert a_meta["channels"] == 2 and a_meta["sample_rate"] == 16000
    assert 0.9 <= a_meta["duration_seconds"] <= 1.1
    a_origins = {p["origin"]: p for p in a_detail["previews"]}
    assert {"derivative_waveform", "derivative_audio"} <= set(a_origins)
    assert client.get(a_origins["derivative_waveform"]["url"]).headers["content-type"] == "image/webp"
    assert client.get(a_origins["derivative_audio"]["url"]).status_code == 200
    assert _snapshot(root) == before


def test_m62_models_textures_hdri_fonts_and_blender_isolation(app_client, tmp_path, monkeypatch):
    from creative_fixtures import blank_font

    client, factory, _ = app_client
    root = tmp_path / "AssetsM62"
    root.mkdir()
    _write_glb(root / "Cube.glb")
    doc, bin_blob = _cube_buffers()
    (root / "Cube.bin").write_bytes(bin_blob)
    doc["buffers"] = [{"uri": "Cube.bin", "byteLength": len(bin_blob)}]
    doc["images"] = [{"uri": "https://evil.invalid/tracker.png"}]
    (root / "Scene.gltf").write_text(json.dumps(doc), encoding="utf-8")
    _write_hdr(root / "Sky.hdr")
    with Image.new("RGB", (24, 24), "teal") as img:
        img.save(root / "Oak_Normal.tga", format="TGA")
    (root / "Toy.blend").write_bytes(b"BLENDER-v300fixture")

    (root / "Sample.ttf").write_bytes(blank_font())
    before = _snapshot(root)

    _login(client)
    lib_id = _create_auto_lib(client, root)
    with factory() as db:
        assert scan_library(db, lib_id, compute_dir_sizes=False)["status"] == "completed"
        assets = {a.original_name: a.id for a in db.scalars(select(Asset).where(Asset.library_id == lib_id))}
        for name in ("Cube.glb", "Scene.gltf", "Sky.hdr", "Oak_Normal.tga", "Toy.blend"):
            assert generate_asset_derivatives(db, assets[name])["status"] in {"completed", "unsupported"}
        assert generate_asset_derivatives(db, assets["Sample.ttf"])["status"] == "completed"

    glb_detail = client.get(f"/api/assets/{assets['Cube.glb']}").json()
    assert glb_detail["technical_metadata"]["media"]["mesh_count"] == 1
    assert glb_detail["technical_metadata"]["media"]["triangle_count"] == 12
    glb_origins = {p["origin"]: p for p in glb_detail["previews"]}
    assert {"derivative_model_thumb", "derivative_model_mesh"} <= set(glb_origins)
    mesh_json = client.get(glb_origins["derivative_model_mesh"]["url"]).json()
    assert len(mesh_json["vertices"]) == 8 and len(mesh_json["indices"]) == 36

    gltf_detail = client.get(f"/api/assets/{assets['Scene.gltf']}").json()
    assert gltf_detail["technical_metadata"]["media"]["has_external_resources"] is True
    assert "https://evil.invalid/tracker.png" in gltf_detail["technical_metadata"]["media"]["external_or_unsafe_resources"]

    hdr_detail = client.get(f"/api/assets/{assets['Sky.hdr']}").json()
    assert hdr_detail["technical_metadata"]["media"]["dynamic_range"] == "hdr"
    assert hdr_detail["previews"][0]["origin"] == "derivative_hdri"

    tga_detail = client.get(f"/api/assets/{assets['Oak_Normal.tga']}").json()
    assert tga_detail["technical_metadata"]["media"]["map_role"] == "normal"

    blend_detail = client.get(f"/api/assets/{assets['Toy.blend']}").json()
    assert blend_detail["capabilities"]["preview"] == "unsupported"

    font_detail = client.get(f"/api/assets/{assets['Sample.ttf']}").json()
    assert font_detail["technical_metadata"]["media"]["font_family"] == "Depot Fixture"
    assert font_detail["previews"][0]["origin"] == "derivative_font"

    # Blender opt-in isolation check (mocked subprocess verifies security flags and cleared env).
    captured = {}

    class _FakeProc:
        def __init__(self, args, **kwargs):
            captured["args"] = args
            captured["env"] = kwargs.get("env") or {}
            out_png = Path(args[args.index("--") + 2])
            Image.new("RGB", (64, 48), "orange").save(out_png, format="PNG")
            self.stdout = io.BytesIO(b"")
            self.stderr = io.BytesIO(b"")
            self.returncode = 0

        def poll(self):
            return 0

        def wait(self, timeout=None):
            return 0

        def kill(self):
            pass

    fake_blender = tmp_path / "blender-fake"
    fake_blender.write_text("", encoding="utf-8")
    monkeypatch.setenv("DEPOT_BLENDER_PATH", str(fake_blender))
    monkeypatch.setenv("DEPOT_BLENDER_RENDER_ENABLED", "true")
    monkeypatch.setenv("BLENDER_USER_SCRIPTS", "C:\\unsafe\\scripts")
    monkeypatch.setattr(media_inspectors.subprocess, "Popen", _FakeProc)
    get_settings.cache_clear()
    try:
        with factory() as db:
            res = generate_asset_derivatives(db, assets["Toy.blend"])
            assert res["status"] == "completed"
        assert "--factory-startup" in captured["args"]
        assert "--disable-autoexec" in captured["args"]
        assert "BLENDER_USER_SCRIPTS" not in captured["env"]
    finally:
        monkeypatch.setenv("DEPOT_BLENDER_RENDER_ENABLED", "false")
        monkeypatch.delenv("DEPOT_BLENDER_PATH", raising=False)
        get_settings.cache_clear()

    assert _snapshot(root) == before


def test_m63_worker_safety_fallback_quota_and_missing_cache(app_client, tmp_path, monkeypatch):
    client, factory, _ = app_client
    root = tmp_path / "SafetyM63"
    root.mkdir()
    wav = root / "Fallback.wav"
    _write_wav(wav, duration_s=0.5, sample_rate=16000, channels=1)
    mp4 = root / "NoTool.mp4"
    mp4.write_bytes(b"\x00\x00\x00\x18ftypisom\x00\x00\x02\x00isom")

    _login(client)
    lib_id = _create_auto_lib(client, root)
    with factory() as db:
        assert scan_library(db, lib_id, compute_dir_sizes=False)["status"] == "completed"
        assets = {a.original_name: a.id for a in db.scalars(select(Asset).where(Asset.library_id == lib_id))}
        artist = db.scalar(select(User).where(User.username == "artist"))
        preview_token, _ = create_api_token(db, artist, "m63-preview", ["search", "preview"])

    # Missing ffmpeg/ffprobe: video reports tool_missing (L1 intact), WAV falls back to stdlib!
    from app import config as app_config

    monkeypatch.setattr(app_config.shutil, "which", lambda _name: None)
    monkeypatch.setattr(app_config.Settings, "resolved_ffmpeg_path", property(lambda _self: None))
    monkeypatch.setattr(app_config.Settings, "resolved_ffprobe_path", property(lambda _self: None))
    monkeypatch.setenv("DEPOT_FFMPEG_PATH", "")
    monkeypatch.setenv("DEPOT_FFPROBE_PATH", "")
    get_settings.cache_clear()
    try:
        with factory() as db:
            res_v = generate_asset_derivatives(db, assets["NoTool.mp4"])
            assert res_v["status"] == "completed" and res_v["preview_status"] == "tool_missing"
            res_w = generate_asset_derivatives(db, assets["Fallback.wav"])
            assert res_w["status"] == "completed" and res_w["outputs"] == 2
            assert db.get(CatalogItem, assets["NoTool.mp4"]).kind == "video"
            audio = db.scalar(select(AssetPreview).where(
                AssetPreview.asset_id == assets["Fallback.wav"], AssetPreview.media_type == "audio",
            ))
            rendered = get_settings().thumbnails_dir / audio.cached_filename
            with wave.open(str(rendered), "rb") as clip, wave.open(str(wav), "rb") as original:
                assert clip.getnchannels() == 1 and clip.getsampwidth() == 1
                assert clip.getframerate() < original.getframerate()
                assert clip.getnframes() <= 30 * clip.getframerate()
            assert rendered.read_bytes() != wav.read_bytes()
    finally:
        get_settings.cache_clear()

    # Scratch dir must be empty
    scratch = get_settings().thumbnails_dir / ".scratch"
    assert not scratch.exists() or list(scratch.iterdir()) == []

    # Cancel prevents publishing
    with factory() as db:
        cancelled = generate_asset_derivatives(db, assets["Fallback.wav"], cancelled=lambda: True)
        assert cancelled["status"] == "cancelled"

    # Deleting cached derivative returns 404 (never original bytes!) to preview-only caller.
    detail = client.get(f"/api/assets/{assets['Fallback.wav']}").json()
    preview_id = detail["previews"][0]["id"]
    with factory() as db:
        preview = db.get(AssetPreview, preview_id)
        cached_file = get_settings().thumbnails_dir / preview.cached_filename
        cached_file.unlink()
    assert client.get(
        f"/api/media/thumbnails/{preview_id}", headers={"Authorization": f"Bearer {preview_token}"},
    ).status_code == 404

    # Stale source replacement refreshes derivative revision
    old_hash = detail["technical_metadata"]["media"]["provenance"]["source_revision"]
    _write_wav(wav, duration_s=0.8, sample_rate=16000, channels=1)
    with factory() as db:
        assert generate_asset_derivatives(db, assets["Fallback.wav"])["status"] == "completed"
    new_detail = client.get(f"/api/assets/{assets['Fallback.wav']}").json()
    assert new_detail["technical_metadata"]["media"]["provenance"]["source_revision"] != old_hash

    # Quota eviction removes oldest unprotected cached derivative
    monkeypatch.setenv("DEPOT_DERIVATIVE_CACHE_MAX_MIB", "1")
    get_settings.cache_clear()
    try:
        old_file = get_settings().thumbnails_dir / "old-blob.webp"
        old_file.write_bytes(b"A" * (600 * 1024))
        old_mtime = time.time() - 3600
        import os
        os.utime(old_file, (old_mtime, old_mtime))
        enforce_derivative_cache_limit(600 * 1024)
        assert not old_file.exists()
    finally:
        get_settings.cache_clear()

    # Abandoned scratch cleanup
    scratch.mkdir(parents=True, exist_ok=True)
    leftover = scratch / "abandoned.tmp"
    leftover.write_bytes(b"stale")
    clean_abandoned_derivative_scratch()
    assert not leftover.exists()


def test_m64_design_and_document_previews_and_safety(app_client, tmp_path):
    client, factory, _ = app_client
    root = tmp_path / "DocsM64"
    root.mkdir()
    _write_minimal_psd(root / "Banner.psd")
    (root / "Logo.svg").write_text(
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 200 100" onload="alert(1)">'
        '<script>alert(1)</script>'
        '<foreignObject><div>nope</div></foreignObject>'
        '<rect x="10" y="10" width="80" height="60" fill="#38bdf8" href="https://evil.invalid/track"/>'
        '</svg>',
        encoding="utf-8",
    )
    _write_ooxml_pptx(root / "Deck.pptx", with_macro=True)
    _write_ooxml_docx(root / "Brief.docx")
    _write_sample_pdf(root / "Spec.pdf", javascript=True)
    _write_sample_pdf(root / "Sealed.pdf", encrypted=True)
    (root / "Notes.txt").write_text("Synthetic production note line one.\nLine two.", encoding="utf-8")
    (root / "Installer.exe").write_bytes(b"MZ inert placeholder")
    (root / "Project.aep").write_bytes(b"placeholder")
    before = _snapshot(root)

    _login(client)
    lib_id = _create_auto_lib(client, root, allow_software=True)
    with factory() as db:
        assert scan_library(db, lib_id, compute_dir_sizes=False)["status"] == "completed"
        assets = {a.original_name: a.id for a in db.scalars(select(Asset).where(Asset.library_id == lib_id))}
        for name, aid in assets.items():
            generate_asset_derivatives(db, aid)

    psd = client.get(f"/api/assets/{assets['Banner.psd']}").json()
    assert psd["technical_metadata"]["media"]["width"] == 16
    assert psd["previews"][0]["origin"] == "derivative_design"

    svg = client.get(f"/api/assets/{assets['Logo.svg']}").json()
    smeta = svg["technical_metadata"]["media"]
    assert smeta["has_active_content"] is True
    assert {"script", "foreignobject", "onload"} <= set(smeta["stripped_active_elements"])
    assert smeta["shape_count"] == 1
    assert svg["previews"][0]["origin"] == "derivative_vector"

    pptx = client.get(f"/api/assets/{assets['Deck.pptx']}").json()
    pmeta = pptx["technical_metadata"]["media"]
    assert pmeta["has_macros"] is True and pmeta["slide_count"] == 1
    assert "Hello Slide Alpha" in pmeta["text_excerpt"]

    docx = client.get(f"/api/assets/{assets['Brief.docx']}").json()
    assert "Brand guidelines" in docx["technical_metadata"]["media"]["text_excerpt"]

    pdf = client.get(f"/api/assets/{assets['Spec.pdf']}").json()
    pdf_meta = pdf["technical_metadata"]["media"]
    assert pdf_meta["has_active_content"] is True and pdf_meta["page_count"] == 1
    assert pdf_meta["title"] == "Studio Brief"

    sealed = client.get(f"/api/assets/{assets['Sealed.pdf']}").json()
    assert sealed["technical_metadata"]["media"]["encrypted"] is True
    assert sealed["capabilities"]["preview"] == "unsupported"

    txt = client.get(f"/api/assets/{assets['Notes.txt']}").json()
    assert txt["technical_metadata"]["media"]["line_count"] == 2
    assert txt["previews"][0]["origin"] == "derivative_document"

    # Executable and unsupported proprietary files never render previews.
    assert client.get(f"/api/assets/{assets['Installer.exe']}").json()["previews"] == []
    assert client.get(f"/api/assets/{assets['Project.aep']}").json()["capabilities"]["preview"] == "unsupported"

    # FTS5 picks up extracted document metadata text!
    assert client.get("/api/assets", params={"q": "Brand guidelines"}).json()["total"] == 1

    # REST derivative trigger endpoint works and returns 202
    job_resp = client.post(f"/api/assets/{assets['Notes.txt']}/derivatives", json={})
    assert job_resp.status_code == 202 and job_resp.json()["job_id"]
    assert _snapshot(root) == before
