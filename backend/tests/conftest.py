"""Shared pytest fixtures mirroring real-world Unreal Engine asset directory layouts."""

from __future__ import annotations

import os
import plistlib
import zipfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from app.config import get_settings
from app.core.security import create_api_token, hash_password
from app.database import get_engine, get_session_factory, reset_engine_for_tests
from app.main import create_app
from app.models import Library, User
from app.services.seed import ensure_schema, seed_defaults


def _write_zip(path: Path, inner_name: str, payload: bytes = b"uasset-mock-data") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(f"{inner_name}/Content/TestMesh.uasset", payload)
        zf.writestr(f"{inner_name}/Config/DefaultEngine.ini", b"[Core]\n")


def _write_png(path: Path, color: tuple[int, int, int] = (245, 158, 11)) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    img = Image.new("RGB", (320, 200), color=color)
    img.save(path, format="PNG")


@pytest.fixture()
def sample_library_dir(tmp_path: Path) -> Path:
    root = tmp_path / "UnrealFixture"
    root.mkdir()

    # 1. Junk files (macOS)
    (root / ".DS_Store").write_bytes(b"junk")
    (root / "._HiddenJunk.zip").write_bytes(b"appledouble")

    # 2. Root-level multi-part 7z archive
    (root / "SpecialOps_UPDATE_UE_5.4+_V2.7z.001").write_bytes(b"part1" * 100)
    (root / "SpecialOps_UPDATE_UE_5.4+_V2.7z.002").write_bytes(b"part2" * 80)

    # 3. Multi-version archive folder with Fab .url shortcut
    dik = root / "Animations" / "Dragon IK Plugin - Universal IK System 4.27, 5.3-5.5"
    _write_zip(dik / "Dragon IK Plugin 4.27.zip", "DragonIK427")
    _write_zip(dik / "Dragon IK Plugin v2.6.5 5.4.zip", "DragonIK54")
    _write_zip(dik / "Dragon IK Plugin v2.6.5 5.5.zip", "DragonIK55")
    (dik / "Dragon IK Plugin _ Fab.url").write_text(
        "[InternetShortcut]\nURL=https://www.fab.com/listings/950a94a9-b25d-4bad-a108-ba190ac91387\n",
        encoding="utf-8",
    )

    # 4. Epic VaultCache folder
    fight = root / "Animations" / "Fighting Animset Pro"
    (fight / "FightingAnimsetPro" / "data").mkdir(parents=True)
    (fight / "FightingAnimsetPro" / "data" / "chunk.bin").write_bytes(b"x" * 256)
    (fight / "FightingAnimsetPro" / "manifest").write_bytes(b"\x0c\xc0\xbe\x44" + b"\x00" * 32)
    (fight / "Fighting Animset Pro _ Fab.url").write_text(
        "[InternetShortcut]\nURL=https://www.fab.com/listings/aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee\n",
        encoding="utf-8",
    )

    # 5. Extracted .uproject with binary plist .webloc
    poly = root / "POLYGON" / "POLYGON - Battle Royale 4.26"
    (poly / "Content").mkdir(parents=True)
    (poly / "Config").mkdir(parents=True)
    (poly / "Content" / "Level.umap").write_bytes(b"umap" * 40)
    (poly / "BattleRoyale.uproject").write_text(
        '{"FileVersion": 3, "EngineAssociation": "4.26", "Description": "Low poly royale"}',
        encoding="utf-8",
    )
    (poly / "Synty.webloc").write_bytes(
        plistlib.dumps({"URL": "https://syntystore.com/products/polygon-battle-royale"}, fmt=plistlib.FMT_BINARY)
    )

    # 6. Extracted .uplugin with Icon128.png & XML .webloc
    gs = root / "Plug-ins" / "3D Gaussians Plugin v1.5 5.3"
    (gs / "Resources").mkdir(parents=True)
    (gs / "Content").mkdir(parents=True)
    _write_png(gs / "Resources" / "Icon128.png", color=(56, 189, 248))
    (gs / "ThreeDGaussians.uplugin").write_text(
        '{"FileVersion":3,"VersionName":"1.5","FriendlyName":"3D Gaussians","Description":"Import Gaussian Splats","CreatedBy":"Akiya Research","EngineVersion":"5.3.0","MarketplaceURL":"com.epicgames.launcher://ue/marketplace/product/410c8105b3aa41d38ab68660295bd7f3"}',
        encoding="utf-8",
    )
    (gs / "3D Gaussians Plugin.webloc").write_bytes(
        plistlib.dumps({"URL": "https://www.fab.com/listings/12345678-1234-1234-1234-123456789012"}, fmt=plistlib.FMT_XML)
    )

    # 7. Typo folder "Enviroments/Desert" nested asset with cover image
    desert = root / "Enviroments" / "Desert" / "Arid Landscape (NANITE) 5.3"
    (desert / "SL_Arid_Landscape" / "Maps").mkdir(parents=True)
    (desert / "SL_Arid_Landscape" / "Materials").mkdir(parents=True)
    (desert / "SL_Arid_Landscape" / "Maps" / "Desert.umap").write_bytes(b"desert" * 50)
    _write_png(desert / "cover.png", color=(234, 88, 12))

    # 8. Dead link hint in Props
    sub = root / "Props" / "Electrical Substation 4.27"
    (sub / "Substation" / "Maps").mkdir(parents=True)
    (sub / "Substation" / "Meshes").mkdir(parents=True)
    (sub / "Page not found - Fab.url").write_text(
        "[InternetShortcut]\nURL=https://www.fab.com/listings/5c621d03-5d1e-4001-b26f-11bf2b8e2691\n",
        encoding="utf-8",
    )

    # 9. Vigilante/West container with standalone zips
    vw = root / "Vigilante" / "West"
    _write_zip(vw / "CL_West_AA_Avenger_v2.0.1.zip", "CL_West_AA_Avenger")
    _write_zip(vw / "CL_West_APC_Coyote_V2.0.2.zip", "CL_West_APC_Coyote")

    # 10. Empty unsorted folder (should be ignored)
    (root / "unsorted").mkdir()

    return root


@pytest.fixture()
def app_client(tmp_path: Path, sample_library_dir: Path, monkeypatch):
    data_dir = tmp_path / "depot_data"
    data_dir.mkdir(parents=True, exist_ok=True)
    db_file = data_dir / "test_depot.db"

    monkeypatch.setenv("DEPOT_DATA_DIR", str(data_dir))
    monkeypatch.setenv("DEPOT_DATABASE_URL", f"sqlite:///{db_file.as_posix()}")
    monkeypatch.setenv("DEPOT_DEFAULT_UNREAL_PATH", str(sample_library_dir))
    monkeypatch.setenv("DEPOT_ADMIN_PASSWORD", "test-admin-pass-123")
    monkeypatch.setenv("DEPOT_ARCHIVE_CACHE_MAX_GB", "0.5")
    get_settings.cache_clear()

    reset_engine_for_tests(f"sqlite:///{db_file.as_posix()}")
    engine = get_engine()
    ensure_schema(engine)
    factory = get_session_factory()
    with factory() as db:
        seed_defaults(db)
        # Add standard user for RBAC tests
        user = User(
            username="artist",
            email="artist@local.depot",
            display_name="Artist User",
            password_hash=hash_password("artist-pass-123"),
            role="user",
            is_active=True,
        )
        db.add(user)
        db.commit()

    app = create_app()
    with TestClient(app) as client:
        yield client, factory, sample_library_dir

    get_settings.cache_clear()
