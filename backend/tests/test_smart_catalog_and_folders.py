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

    # AE bundle detected as pack AND useful inner files inventoried as members (Phase 3A: inventory before grouping)
    assert "Video/Logo Reveals/Phone Ad" in by_rel
    ae_pack = by_rel["Video/Logo Reveals/Phone Ad"]
    assert ae_pack.package_format == "aep"
    assert ae_pack.category_slug == "motion-video"
    assert ae_pack.kind == "motion_project"
    assert "Video/Logo Reveals/Phone Ad/Phone_Promo.aep" in by_rel
    assert ae_pack.previews  # picked up preview.jpg
    ae_group = next((g for g in res.groups if g.boundary_key == "Video/Logo Reveals/Phone Ad"), None)
    assert ae_group is not None and ae_group.group_kind == "product_pack"
    assert any(m.relative_path.endswith("Phone_Promo.aep") and m.role == "lead" for m in ae_group.members)

    # Keynote bundle remains an opaque macOS package document, zero loose Data/ JPGs
    assert "Keynote/Levi/Levi.key" in by_rel
    key_pack = by_rel["Keynote/Levi/Levi.key"]
    assert key_pack.package_format == "key"
    assert key_pack.category_slug == "documents-templates"
    assert key_pack.kind == "document"
    assert not any("Levi.key/Data" in p for p in by_rel)

    # Phase 3A: All 12 frames remain independently addressable physical assets AND form 1 virtual sequence group!
    seq_frames = [a for a in res.assets if a.relative_path.startswith("VFX/Glow/RADIOWAVES GLOW")]
    assert len(seq_frames) == 12
    assert all(a.kind != "image_sequence" for a in seq_frames)
    assert "VFX/Glow/RADIOWAVES GLOW0001.png" in by_rel
    glow_groups = [
        g for g in res.groups
        if g.group_kind == "sequence" and g.boundary_key.startswith("VFX/Glow/")
    ]
    assert len(glow_groups) == 1
    assert len(glow_groups[0].members) == 12
    assert [m.sort_order for m in glow_groups[0].members] == list(range(1, 13))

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


def test_multi_platform_adapters_and_unreal_subtree_delegation(tmp_path: Path):
    import zipfile

    root = tmp_path / "multi_platform_lib"

    # 1. Embedded Unreal/ category tree -> MUST auto-delegate to Unreal pack discovery (NEVER collapse into 1 'Unreal' asset!)
    ue_anim = root / "Unreal" / "Animations" / "Dragon IK Plugin 5.4"
    ue_anim.mkdir(parents=True)
    with zipfile.ZipFile(ue_anim / "DragonIK_5.4.zip", "w") as zf:
        zf.writestr("DragonIK/Content/Anim.uasset", b"\xc1\x83\x2a\x9e" + b"\x00" * 32)
    (ue_anim / "Dragon IK _ Fab.url").write_text(
        "[InternetShortcut]\nURL=https://www.fab.com/listings/950a94a9-b25d-4bad-a108-ba190ac91387\n",
        encoding="utf-8",
    )
    ue_env = root / "Unreal" / "Enviroments" / "Desert" / "Arid Landscape 5.3"
    (ue_env / "SL_Arid" / "Maps").mkdir(parents=True)
    (ue_env / "SL_Arid" / "Materials").mkdir(parents=True)
    (ue_env / "SL_Arid" / "Maps" / "Desert.umap").write_bytes(b"\xc1\x83\x2a\x9e" + b"\x00" * 32)
    ue_veh = root / "Unreal" / "Vigilante"
    ue_veh.mkdir(parents=True)
    with zipfile.ZipFile(ue_veh / "CL_APC_v2.zip", "w") as zf:
        zf.writestr("APC/Content/Mesh.uasset", b"\xc1\x83\x2a\x9e" + b"\x00" * 32)

    # 2. Unity Engine project
    unity_dir = root / "Unity" / "DungeonKit"
    (unity_dir / "Assets" / "Scenes").mkdir(parents=True)
    (unity_dir / "ProjectSettings").mkdir(parents=True)
    (unity_dir / "ProjectSettings" / "ProjectVersion.txt").write_text(
        "m_EditorVersion: 6000.0.23f1\n", encoding="utf-8"
    )
    (unity_dir / "Assets" / "Scenes" / "Main.unity").write_text("scene", encoding="utf-8")

    # 3. Godot Engine project
    godot_dir = root / "Godot" / "SpaceShooter"
    godot_dir.mkdir(parents=True)
    (godot_dir / "project.godot").write_text(
        '[application]\nconfig/name="Space Shooter"\nconfig/features=PackedStringArray("4.3", "Forward Plus")\n',
        encoding="utf-8",
    )

    # 4. Blender 3D pack with companion textures/
    blend_dir = root / "Models" / "SciFi_Crate"
    blend_dir.mkdir(parents=True)
    (blend_dir / "Crate.blend").write_bytes(b"BLENDER-v305" + b"\x00" * 32)
    _write_png(blend_dir / "textures" / "crate_albedo.png")
    _write_png(blend_dir / "textures" / "crate_normal.png")

    # 5. Webfont kit
    wf_dir = root / "Fonts" / "AnotherBrushPen" / "anotherBrushPen_Webfont"
    wf_dir.mkdir(parents=True)
    (wf_dir / "anotherBrushPen-webfont.woff").write_bytes(b"wOFF" + b"\x00" * 32)
    (wf_dir / "anotherBrushPen-webfont.svg").write_text('<svg xmlns="http://www.w3.org/2000/svg"><path d="M0 0h10"/></svg>', encoding="utf-8")
    (wf_dir / "stylesheet.css").write_text("@font-face {}", encoding="utf-8")

    # 6. PBR Material pack (leaf folder with >= 2 distinct PBR roles)
    pbr_dir = root / "Materials" / "RedBrick"
    _write_png(pbr_dir / "RedBrick_4K_Albedo.png", color=(180, 60, 40))
    _write_png(pbr_dir / "RedBrick_4K_Normal.png", color=(128, 128, 255))
    _write_png(pbr_dir / "RedBrick_4K_Roughness.png", color=(140, 140, 140))

    reader = ReadOnlyLibrary("lib-platforms", root)
    res = AutomaticDiscoveryHandler({}, None).discover(reader, DiscoveryRequest())
    by_rel = {a.relative_path: a for a in res.assets}

    # Unreal subtree delegated cleanly (NOT collapsed into 'Unreal')
    assert "Unreal" not in by_rel
    assert "Unreal/Animations/Dragon IK Plugin 5.4" in by_rel
    drag = by_rel["Unreal/Animations/Dragon IK Plugin 5.4"]
    assert drag.handler_id == "unreal"
    assert drag.category_slug == "animations"
    assert "5.4" in drag.ue_versions
    assert drag.links and "fab.com" in drag.links[0].url
    assert "Unreal/Enviroments/Desert/Arid Landscape 5.3" in by_rel
    assert by_rel["Unreal/Enviroments/Desert/Arid Landscape 5.3"].category_slug == "environments"
    assert "Unreal/Vigilante/CL_APC_v2.zip" in by_rel
    assert by_rel["Unreal/Vigilante/CL_APC_v2.zip"].category_slug == "vehicles"

    # Unity, Godot, Blender 3D Pack, Webfont Kit, PBR Material Pack
    assert "Unity/DungeonKit" in by_rel
    assert by_rel["Unity/DungeonKit"].technical_metadata["platform"]["engine_version"] == "6000.0.23f1"
    assert by_rel["Unity/DungeonKit"].applications == ("unity",)

    assert "Godot/SpaceShooter" in by_rel
    assert by_rel["Godot/SpaceShooter"].title == "Space Shooter"
    assert by_rel["Godot/SpaceShooter"].technical_metadata["platform"]["engine_version"] == "4.3"

    assert "Models/SciFi_Crate" in by_rel
    assert by_rel["Models/SciFi_Crate"].category_slug == "3d-models"
    assert "blender" in by_rel["Models/SciFi_Crate"].applications
    # Phase 3A: useful companions remain individually indexed and linked to their parent pack
    assert "Models/SciFi_Crate/Crate.blend" in by_rel
    assert "Models/SciFi_Crate/textures/crate_albedo.png" in by_rel
    crate_grp = next((g for g in res.groups if g.boundary_key == "Models/SciFi_Crate"), None)
    assert crate_grp is not None and any(m.relative_path.endswith("crate_albedo.png") for m in crate_grp.members)

    assert "Fonts/AnotherBrushPen/anotherBrushPen_Webfont" in by_rel
    assert by_rel["Fonts/AnotherBrushPen/anotherBrushPen_Webfont"].category_slug == "fonts"
    assert "Fonts/AnotherBrushPen/anotherBrushPen_Webfont/anotherBrushPen-webfont.woff" in by_rel

    assert "Materials/RedBrick" in by_rel
    pbr = by_rel["Materials/RedBrick"]
    assert pbr.package_format == "pbr_material"
    assert pbr.category_slug == "materials"
    assert pbr.previews and pbr.previews[0].relative_path.endswith("RedBrick_4K_Albedo.png")


def test_rescan_refreshes_categories_prunes_superseded_children_and_serves_safe_svg_and_audio(app_client, tmp_path: Path):
    import math
    import struct
    import wave

    from app.models.taxonomy import Category

    client, factory, _ = app_client
    root = tmp_path / "rescan_svg_audio_lib"

    # SVG with <path> AND dangerous <script> + onload
    svg_path = root / "Icons" / "star.svg"
    svg_path.parent.mkdir(parents=True)
    svg_path.write_text(
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 100" onload="alert(1)">'
        '<script>evil()</script>'
        '<path d="M50 5 L61 38 L95 38 L68 58 L79 91 L50 71 L21 91 L32 58 L5 38 L39 38 Z" fill="#f59e0b"/>'
        '</svg>',
        encoding="utf-8",
    )
    # PNG icon (should classify as graphics, NOT photography)
    _write_png(root / "Icons" / "badge.png", color=(20, 160, 220))
    # WAV sound for inline streaming test
    wav_path = root / "Sounds" / "beep.wav"
    wav_path.parent.mkdir(parents=True)
    with wave.open(str(wav_path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(8000)
        frames = b"".join(struct.pack("<h", int(8000 * math.sin(2 * math.pi * 440 * i / 8000))) for i in range(800))
        wf.writeframes(frames)
    # Opaque Keynote bundle so we can verify preserved boundary-conflict child row
    key_dir = root / "Decks" / "Pitch.key"
    (key_dir / "Data").mkdir(parents=True)
    (key_dir / "index.apxl").write_text("<presentation/>", encoding="utf-8")
    _write_png(key_dir / "Data" / "slide_1.png")

    with factory() as db:
        lib = Library(name="RescanTest", library_type="automatic", root_path=str(root))
        db.add(lib)
        db.commit()
        db.refresh(lib)
        lib_id = lib.id

    with factory() as db:
        first = scan_library(db, lib_id)
        assert first["status"] == "completed"

        # Simulate legacy stale state: badge.png mislabeled as photography, star.svg as miscellaneous,
        # plus a pre-existing child row inside opaque Decks/Pitch.key/Data/slide_1.png
        photo_cat = db.scalar(select(Category).where(Category.slug == "photography"))
        misc_cat = db.scalar(select(Category).where(Category.slug == "miscellaneous"))
        badge = db.scalar(select(Asset).where(Asset.library_id == lib_id, Asset.relative_path == "Icons/badge.png"))
        star = db.scalar(select(Asset).where(Asset.library_id == lib_id, Asset.relative_path == "Icons/star.svg"))
        badge.category_id = photo_cat.id
        star.category_id = misc_cat.id
        stale_child = Asset(
            library_id=lib_id,
            relative_path="Decks/Pitch.key/Data/slide_1.png",
            title="slide_1",
            original_name="slide_1.png",
            slug="slide-1",
            category_id=photo_cat.id,
            package_format="png",
        )
        db.add(stale_child)
        db.commit()

    # Normal incremental rescan (force=False) MUST fix stale categories and MUST NOT hard-delete
    # existing records under changed boundaries (Phase 1A: preserve history + emit review warning).
    with factory() as db:
        rescan = scan_library(db, lib_id, force=False)
        assert rescan["status"] == "completed"
        assert rescan["pruned"] == 0
        assert any("Preserved" in w and "review required" in w for w in rescan["warnings"])
        badge = db.scalar(select(Asset).where(Asset.library_id == lib_id, Asset.relative_path == "Icons/badge.png"))
        star = db.scalar(select(Asset).where(Asset.library_id == lib_id, Asset.relative_path == "Icons/star.svg"))
        wav = db.scalar(select(Asset).where(Asset.library_id == lib_id, Asset.relative_path == "Sounds/beep.wav"))
        assert db.get(Category, badge.category_id).slug == "graphics"
        assert db.get(Category, star.category_id).slug == "graphics"
        assert db.get(Category, wav.category_id).slug == "audio"
        assert db.scalar(select(Asset).where(Asset.library_id == lib_id, Asset.relative_path == "Decks/Pitch.key/Data/slide_1.png")) is not None
        star_id = star.id
        wav_id = wav.id
        artist = db.scalar(select(User).where(User.username == "artist"))
        token, _ = create_api_token(db, artist, "svg-stream-test")
        headers = {"Authorization": f"Bearer {token}"}

    # Verify SVG scan-time native preview is sanitized and served with strict CSP + nosniff
    detail = client.get(f"/api/assets/{star_id}", headers=headers)
    assert detail.status_code == 200
    prev_url = detail.json()["primary_preview_url"]
    assert prev_url is not None
    svg_resp = client.get(prev_url, headers=headers)
    assert svg_resp.status_code == 200
    assert svg_resp.headers["content-type"].startswith("image/svg+xml")
    assert "sandbox" in svg_resp.headers.get("content-security-policy", "")
    assert svg_resp.headers.get("x-content-type-options") == "nosniff"
    assert b"<path" in svg_resp.content
    assert b"<script" not in svg_resp.content
    assert b"onload" not in svg_resp.content

    # Verify authorized audio streaming works and respects live ACL
    audio_resp = client.get(f"/api/media/stream/{wav_id}", headers=headers)
    assert audio_resp.status_code == 200
    assert audio_resp.headers["content-type"].startswith("audio/wav")
    assert len(audio_resp.content) > 44

    with factory() as db:
        db.get(CatalogOccurrence, wav_id).allowed_operations_json = json.dumps(["search"])
        db.commit()
    assert client.get(f"/api/media/stream/{wav_id}", headers=headers).status_code == 404


def test_unreal_assets_inside_automatic_library_enrich_while_non_unreal_stay_local_only(app_client, tmp_path: Path):
    import zipfile
    import httpx
    from app.services.enrichment import enrich_asset_sync

    _client, factory, _ = app_client
    root = tmp_path / "auto_with_unreal"

    # Delegated Unreal pack with Fab link (title includes 'Realistic' + 'Animation' to exercise overlapping heuristic & Fab tags)
    ue_pack = root / "Unreal" / "Animations" / "Realistic Dragon Animation Pack 5.4"
    ue_pack.mkdir(parents=True)
    with zipfile.ZipFile(ue_pack / "DragonIK_5.4.zip", "w") as zf:
        zf.writestr("DragonIK/Content/Anim.uasset", b"\xc1\x83\x2a\x9e" + b"\x00" * 32)
    (ue_pack / "Dragon IK _ Fab.url").write_text(
        "[InternetShortcut]\nURL=https://www.fab.com/listings/950a94a9-b25d-4bad-a108-ba190ac91387\n",
        encoding="utf-8",
    )
    # Delegated Unreal Vigilante pack
    vig_dir = root / "Unreal" / "Vigilante"
    vig_dir.mkdir(parents=True)
    with zipfile.ZipFile(vig_dir / "CL_West_AA_Avenger_v2.0.1.zip", "w") as zf:
        zf.writestr("Avenger/Content/Mesh.uasset", b"\xc1\x83\x2a\x9e" + b"\x00" * 32)
    # Non-Unreal asset in same Automatic library -> must stay local_only
    _write_png(root / "Icons" / "logo.png")

    with factory() as db:
        lib = Library(name="MixedAuto", library_type="automatic", root_path=str(root))
        db.add(lib)
        db.commit()
        db.refresh(lib)
        lib_id = lib.id

    with factory() as db:
        assert scan_library(db, lib_id, compute_dir_sizes=False)["status"] == "completed"
        dragon = db.scalar(select(Asset).where(Asset.library_id == lib_id, Asset.relative_path == "Unreal/Animations/Realistic Dragon Animation Pack 5.4"))
        avenger = db.scalar(select(Asset).where(Asset.library_id == lib_id, Asset.relative_path == "Unreal/Vigilante/CL_West_AA_Avenger_v2.0.1.zip"))
        logo = db.scalar(select(Asset).where(Asset.library_id == lib_id, Asset.relative_path == "Icons/logo.png"))
        assert dragon is not None and avenger is not None and logo is not None

        outbound_calls: list[str] = []

        def _mock_fab(request: httpx.Request) -> httpx.Response:
            outbound_calls.append(str(request.url))
            return httpx.Response(404)

        # Phase 1C: External provider fetches are blocked by default pending Milestone M;
        # zero outbound requests may fire, while local extraction/heuristics still succeed.
        with httpx.Client(transport=httpx.MockTransport(_mock_fab)) as mock_http:
            res_dragon = enrich_asset_sync(db, dragon.id, client=mock_http, rate_limit_sec=0.0)
            res_avenger = enrich_asset_sync(db, avenger.id, client=mock_http, allow_fab_search_fallback=False, rate_limit_sec=0.0)
            res_logo = enrich_asset_sync(db, logo.id, client=mock_http, rate_limit_sec=0.0)

        assert outbound_calls == []
        assert res_dragon["external_blocked"] is True
        assert res_dragon["status"] in ("local_only", "local_enriched")

        db.refresh(avenger)
        assert avenger.publisher == "Vigilante"
        assert "Avenger" in avenger.description
        assert res_avenger["status"] in ("local_only", "local_enriched")

        # Non-Unreal automatic asset MUST remain strictly local_only
        assert res_logo == {"status": "local_only", "skipped_remote": True}


