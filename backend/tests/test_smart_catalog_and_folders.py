"""Tests for universal creative categories, non-Unreal pack/sequence collapsing, Explorer folder API, and agent folder context."""

from __future__ import annotations

import json
from pathlib import Path

from PIL import Image
from sqlalchemy import select

from app.core.security import create_api_token
from app.models.asset import Asset
from app.models.catalog import CatalogOccurrence
from app.models.library import Library
from app.models.user import User
from app.services.automatic_discovery import AutomaticDiscoveryHandler
from app.services.creative_formats import infer_creative_category
from app.services.handler_contracts import DiscoveryRequest, ReadOnlyLibrary
from app.services.indexer import scan_library


def _write_png(path: Path, color: tuple[int, int, int] = (40, 120, 220), size: tuple[int, int] = (64, 64)) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", size, color=color).save(path, format="PNG")


def _write_jpg(path: Path, color: tuple[int, int, int] = (200, 120, 40), exif_make: str | None = None) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    img = Image.new("RGB", (64, 64), color=color)
    if exif_make:
        exif = img.getexif()
        exif[0x010F] = exif_make  # Make
        exif[0x0110] = "EOS R5"   # Model
        img.save(path, format="JPEG", exif=exif)
    else:
        img.save(path, format="JPEG")


def test_universal_smart_category_classification():
    # Design PNG without EXIF must NOT default to photography
    assert infer_creative_category("Icons/button_primary.png", "photo", "png")[0] == "graphics"
    assert infer_creative_category("UI/badge.webp", "photo", "webp")[0] == "graphics"
    assert infer_creative_category("Vectors/logo.svg", "vector", "svg")[0] == "graphics"
    assert infer_creative_category("Templates/poster.psd", "design_document", "psd")[0] == "graphics"

    # Textures & materials signals
    assert infer_creative_category("Textures/brick_wall_albedo.png", "photo", "png")[0] == "textures"
    assert infer_creative_category("Props/wood_normal.jpg", "photo", "jpg")[0] == "textures"
    assert infer_creative_category("Shaders/metal_roughness.tga", "texture", "tga")[0] == "textures"

    # Brushes, actions, swatches, presets
    assert infer_creative_category("Brushes/ink_pack.abr", "preset", "abr")[0] == "brushes-presets"
    assert infer_creative_category("Actions/portrait.atn", "preset", "atn")[0] == "brushes-presets"
    assert infer_creative_category("LUTs/cinematic.cube", "lut", "cube")[0] == "brushes-presets"
    assert infer_creative_category("Brushes/Swirls/stroke_01.png", "photo", "png")[0] == "brushes-presets"

    # Fonts, audio, motion/video, 3D models, docs
    assert infer_creative_category("Fonts/Inter-Bold.ttf", "font", "ttf")[0] == "fonts"
    assert infer_creative_category("SFX/whoosh.wav", "audio", "wav")[0] == "audio"
    assert infer_creative_category("Video/intro_loop.mp4", "video", "mp4")[0] == "motion-video"
    assert infer_creative_category("Motion/opener.aep", "motion_project", "aep")[0] == "motion-video"
    assert infer_creative_category("Models/chair.fbx", "model", "fbx")[0] == "3d-models"
    assert infer_creative_category("Docs/Brand_Manual.pdf", "document", "pdf")[0] == "documents-templates"
    assert infer_creative_category("Decks/Pitch.key", "document", "key")[0] == "documents-templates"

    # Genuine photography: RAW, EXIF camera metadata, camera prefixes, or photo folders
    assert infer_creative_category("Shoots/frame.cr2", "camera_original", "cr2")[0] == "photography"
    assert infer_creative_category("Misc/sunset.jpg", "photo", "jpg", photo_meta={"make": "Canon"})[0] == "photography"
    assert infer_creative_category("Trip/DSC_0412.JPG", "photo", "jpg")[0] == "photography"
    assert infer_creative_category("Stock Photos/mountain.jpg", "photo", "jpg")[0] == "photography"


def test_creative_bundle_and_sequence_collapsing(tmp_path: Path):
    root = tmp_path / "design_library"

    # 1. After Effects template bundle with (Footage) subfolder -> 1 collapsed motion_project
    ae_dir = root / "Video" / "Logo Reveals" / "Phone Ad"
    ae_dir.mkdir(parents=True)
    (ae_dir / "Phone_Promo.aep").write_bytes(b"RIFX" + b"\x00" * 64)
    _write_jpg(ae_dir / "preview.jpg", color=(80, 180, 120))
    for i in range(1, 13):
        _write_png(ae_dir / "(Footage)" / "materials" / f"phone_frame_{i:04d}.png", color=(i * 15, 50, 90))

    # 2. macOS Keynote .key package directory -> 1 collapsed document
    key_dir = root / "Keynote" / "Levi" / "Levi.key"
    (key_dir / "Data").mkdir(parents=True)
    (key_dir / "index.apxl").write_text("<presentation/>", encoding="utf-8")
    _write_jpg(key_dir / "preview.jpg", color=(240, 180, 30))
    for i in range(1, 6):
        _write_jpg(key_dir / "Data" / f"slide_{i}.jpg", color=(30, 30, i * 40))

    # 3. Numbered render sequence (12 frames, 4 digits) -> 1 collapsed image_sequence
    seq_dir = root / "VFX" / "Glow"
    for i in range(1, 13):
        _write_png(seq_dir / f"RADIOWAVES GLOW{i:04d}.png", color=(20, 200, 80))

    # 4. Camera roll (IMG_0001..IMG_0010.jpg) -> MUST NOT collapse into an image sequence
    cam_dir = root / "Photos" / "Vacation"
    for i in range(1, 11):
        _write_jpg(cam_dir / f"IMG_{i:04d}.jpg", exif_make="Sony")

    # 5. HTML page + companion *_files folder -> companion folder skipped
    docs_dir = root / "Docs"
    docs_dir.mkdir(parents=True)
    (docs_dir / "Help.html").write_text("<html><body>Help</body></html>", encoding="utf-8")
    _write_png(docs_dir / "Help_files" / "header.png")

    reader = ReadOnlyLibrary("lib-creative", root)
    res = AutomaticDiscoveryHandler({}, None).discover(reader, DiscoveryRequest())
    by_rel = {a.relative_path: a for a in res.assets}

    # AE bundle collapsed to 1 pack, zero loose (Footage) frames
    assert "Video/Logo Reveals/Phone Ad" in by_rel
    ae_pack = by_rel["Video/Logo Reveals/Phone Ad"]
    assert ae_pack.package_format == "aep"
    assert ae_pack.category_slug == "motion-video"
    assert ae_pack.kind == "motion_project"
    assert not any("(Footage)" in p for p in by_rel)
    assert ae_pack.previews  # picked up preview.jpg, not (Footage)

    # Keynote bundle collapsed to 1 document, zero loose Data/ JPGs
    assert "Keynote/Levi/Levi.key" in by_rel
    key_pack = by_rel["Keynote/Levi/Levi.key"]
    assert key_pack.package_format == "key"
    assert key_pack.category_slug == "documents-templates"
    assert key_pack.kind == "document"
    assert not any("Levi.key/Data" in p for p in by_rel)

    # Numbered render sequence collapsed to 1 image_sequence using middle frame
    seq_assets = [a for a in res.assets if a.kind == "image_sequence"]
    assert len(seq_assets) == 1
    seq = seq_assets[0]
    assert seq.category_slug == "motion-video"
    assert seq.technical_metadata["sequence"]["frame_count"] == 12
    assert seq.file_count == 12
    assert seq.previews and "0007" in seq.previews[0].relative_path
    assert not any("RADIOWAVES GLOW0001.png" in p for p in by_rel)

    # Camera roll NOT collapsed (all 10 remain individual photography assets)
    cam_assets = [a for a in res.assets if a.relative_path.startswith("Photos/Vacation/IMG_")]
    assert len(cam_assets) == 10
    assert all(a.category_slug == "photography" for a in cam_assets)

    # HTML companion *_files skipped, Guide.html kept
    assert "Docs/Help.html" in by_rel
    assert not any("Help_files" in p for p in by_rel)


def test_folder_browser_api_recursive_toggle_and_permission_isolation(app_client, tmp_path: Path):
    client, factory, _ = app_client
    root = tmp_path / "explorer_lib"

    # Root-level asset + nested folders
    _write_png(root / "root_banner.png", color=(220, 60, 60))
    _write_png(root / "Textures" / "Wood" / "oak_albedo.png", color=(150, 90, 40))
    _write_png(root / "Textures" / "Wood" / "pine_albedo.png", color=(180, 130, 70))
    _write_png(root / "Textures" / "Metal" / "steel_normal.png", color=(110, 120, 140))
    _write_png(root / "Graphics" / "logo_mark.png", color=(30, 170, 240))
    _write_png(root / "Private" / "secret_deck.png", color=(10, 10, 10))

    with factory() as db:
        lib = Library(name="StudioAssets", library_type="automatic", root_path=str(root))
        db.add(lib)
        db.commit()
        db.refresh(lib)
        lib_id = lib.id

    with factory() as db:
        scan_library(db, lib_id)

    with factory() as db:
        artist = db.scalar(select(User).where(User.username == "artist"))
        artist_token, _ = create_api_token(db, artist, "folder-test")
        headers = {"Authorization": f"Bearer {artist_token}"}

    # 1. Root folder browse
    r = client.get(f"/api/assets/folders?library_id={lib_id}", headers=headers)
    assert r.status_code == 200
    body = r.json()
    assert body["current_folder"] == ""
    assert body["direct_asset_count"] == 1
    assert body["total_asset_count"] == 6
    sub_names = [s["name"] for s in body["subfolders"]]
    assert sub_names == ["Graphics", "Private", "Textures"]
    tex_card = next(s for s in body["subfolders"] if s["name"] == "Textures")
    assert tex_card["asset_count"] == 3
    assert tex_card["subfolder_count"] == 2
    assert tex_card["dominant_category"]["slug"] == "textures"
    assert len(tex_card["preview_urls"]) == 3
    # Tree includes nested children under Textures
    tex_tree = next(n for n in body["tree"] if n["name"] == "Textures")
    assert [c["name"] for c in tex_tree["children"]] == ["Metal", "Wood"]

    # 2. Direct vs recursive listing on /api/assets
    r_direct = client.get(f"/api/assets?library_id={lib_id}&folder_recursive=false", headers=headers)
    assert r_direct.status_code == 200
    assert r_direct.json()["total"] == 1
    assert r_direct.json()["items"][0]["original_name"] == "root_banner.png"

    r_tex_direct = client.get(
        f"/api/assets?library_id={lib_id}&folder=Textures&folder_recursive=false", headers=headers
    )
    assert r_tex_direct.status_code == 200
    assert r_tex_direct.json()["total"] == 0  # all assets are inside Textures/Wood & Textures/Metal

    r_tex_rec = client.get(
        f"/api/assets?library_id={lib_id}&folder=Textures&folder_recursive=true", headers=headers
    )
    assert r_tex_rec.status_code == 200
    assert r_tex_rec.json()["total"] == 3

    # 3. Subfolder drilldown breadcrumbs
    r_wood = client.get(f"/api/assets/folders?library_id={lib_id}&folder=Textures/Wood&include_tree=false", headers=headers)
    assert r_wood.status_code == 200
    wood_body = r_wood.json()
    assert wood_body["breadcrumbs"] == [
        {"name": "Textures", "path": "Textures"},
        {"name": "Wood", "path": "Textures/Wood"},
    ]
    assert wood_body["direct_asset_count"] == 2
    assert wood_body["subfolders"] == []
    assert wood_body["tree"] == []

    # 4. Permission isolation: deny SEARCH on Private/secret_deck.png and deny PREVIEW on Graphics/logo_mark.png
    with factory() as db:
        secret = db.scalar(select(Asset).where(Asset.library_id == lib_id, Asset.relative_path == "Private/secret_deck.png"))
        logo = db.scalar(select(Asset).where(Asset.library_id == lib_id, Asset.relative_path == "Graphics/logo_mark.png"))
        db.get(CatalogOccurrence, secret.id).allowed_operations_json = json.dumps([])
        db.get(CatalogOccurrence, logo.id).allowed_operations_json = json.dumps(["search"])
        db.commit()

    r_perm = client.get(f"/api/assets/folders?library_id={lib_id}", headers=headers)
    assert r_perm.status_code == 200
    perm_body = r_perm.json()
    perm_names = [s["name"] for s in perm_body["subfolders"]]
    assert "Private" not in perm_names  # completely hidden when zero searchable assets
    assert not any(n["name"] == "Private" for n in perm_body["tree"])
    gfx_card = next(s for s in perm_body["subfolders"] if s["name"] == "Graphics")
    assert gfx_card["asset_count"] == 1
    assert gfx_card["preview_urls"] == []  # preview permission denied -> zero leaked thumbnails


def test_agent_context_includes_folder_summaries_within_budget(app_client, tmp_path: Path):
    client, factory, _ = app_client
    root = tmp_path / "agent_ctx_lib"
    _write_png(root / "Textures" / "Wood" / "oak_albedo.png")
    _write_png(root / "Textures" / "Wood" / "walnut_albedo.png")
    _write_png(root / "Private" / "hidden_albedo.png")

    with factory() as db:
        lib = Library(name="AgentLib", library_type="automatic", root_path=str(root))
        db.add(lib)
        db.commit()
        db.refresh(lib)
        lib_id = lib.id

    with factory() as db:
        scan_library(db, lib_id)

    with factory() as db:
        artist = db.scalar(select(User).where(User.username == "artist"))
        hidden = db.scalar(select(Asset).where(Asset.library_id == lib_id, Asset.relative_path == "Private/hidden_albedo.png"))
        db.get(CatalogOccurrence, hidden.id).allowed_operations_json = json.dumps([])
        db.commit()
        token, _ = create_api_token(db, artist, "agent-ctx")
        headers = {"Authorization": f"Bearer {token}"}

    # Generous budget -> includes compact folder_contexts without restricted folders
    r = client.post(
        "/api/search/context",
        json={"library_id": lib_id, "max_bytes": 4000, "limit": 10},
        headers=headers,
    )
    assert r.status_code == 200
    assert len(r.content) <= 4000
    payload = r.json()
    assert "folder_contexts" in payload
    folders = [f["folder"] for f in payload["folder_contexts"]]
    assert "Textures/Wood" in folders
    assert "Private" not in folders

    # Tight budget -> stays strictly within max_bytes
    r_tight = client.post(
        "/api/search/context",
        json={"library_id": lib_id, "max_bytes": 1100, "limit": 10},
        headers=headers,
    )
    assert r_tight.status_code == 200
    assert len(r_tight.content) <= 1100
