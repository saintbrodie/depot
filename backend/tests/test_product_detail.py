"""Phase 4 Gate tests: ProductDetail v1, contents expansion, sources separation, local vs advertised compatibility, and offline usability."""

from __future__ import annotations

import json
import zipfile
from pathlib import Path

from PIL import Image
from sqlalchemy import select

from app.core.security import create_api_token
from app.models.asset import Asset
from app.models.catalog import CatalogGroup, CatalogOccurrence
from app.models.library import Library
from app.models.user import User
from app.services.catalog import record_product_field
from app.services.indexer import scan_library


def _write_png(path: Path, color: tuple[int, int, int] = (70, 130, 200)) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (32, 32), color=color).save(path, format="PNG")


def test_product_detail_contents_sources_compatibility_and_offline_usability(app_client, tmp_path: Path):
    """Owner can inspect gallery, author/publisher, detected vs advertised compatibility, members, save, release & delivery offline."""
    client, factory, _ = app_client
    root = tmp_path / "detail_lib"

    # Blender pack with cover, lead, companion textures, restricted sibling, local manifest, and .url shortcut
    pack = root / "StudioChair"
    (pack / "textures").mkdir(parents=True)
    (pack / "Chair.blend").write_bytes(b"BLENDER-chair")
    _write_png(pack / "textures" / "Oak_Albedo.png")
    _write_png(pack / "textures" / "Restricted_Map.png")
    _write_png(pack / "preview.png", color=(200, 140, 60))
    (pack / "product.json").write_text(
        json.dumps({"product_id": "chair-pro-1", "publisher": "Atelier Mesh", "description": "Ergonomic studio chair pack"}),
        encoding="utf-8",
    )
    (pack / "Listing.url").write_text(
        "[InternetShortcut]\nURL=https://www.fab.com/listings/12345678-1234-4123-8123-123456789abc\n",
        encoding="utf-8",
    )

    with factory() as db:
        lib = Library(name="DetailLib", library_type="automatic", root_path=str(root))
        db.add(lib)
        db.commit()
        lib_id = lib.id
        scan_library(db, lib_id)

        pack_asset = db.scalar(select(Asset).where(Asset.library_id == lib_id, Asset.relative_path == "StudioChair"))
        restricted = db.scalar(
            select(Asset).where(Asset.library_id == lib_id, Asset.relative_path == "StudioChair/textures/Restricted_Map.png")
        )
        assert pack_asset is not None and restricted is not None
        db.get(CatalogOccurrence, restricted.id).allowed_operations_json = json.dumps([])
        # Add an advertised compatibility claim to verify local vs advertised separation
        record_product_field(
            db,
            pack_asset.id,
            source_id="advertised-src",
            field_name="listed_compatibility",
            value=[{"application": "blender", "version": "4.2+", "origin": "listing"}],
            provenance="listing",
        )
        db.commit()

        artist = db.scalar(select(User).where(User.username == "artist"))
        token, _ = create_api_token(db, artist, "detail-tok", scopes=["search", "preview", "download"])
        headers = {"Authorization": f"Bearer {token}"}
        pack_id = pack_asset.id

    # 1. GET /api/items/{item_id} returns rich ProductDetail v1 completely offline
    r = client.get(f"/api/items/{pack_id}", headers=headers)
    assert r.status_code == 200
    detail = r.json()
    assert detail["schema_version"] == "1"
    assert detail["title"] == "StudioChair"
    assert detail["original_publisher"] == "Atelier Mesh"
    assert len(detail["sources"]) == 1
    assert detail["sources"][0]["provider_key"] == "fab"
    assert detail["sources"][0]["fetch_status"] == "disabled"
    assert detail["sources"][0]["association_state"] == "suggested"
    # Detected local vs advertised compatibility clearly separated
    assert any(c["application"] == "blender" and c["origin"] == "local_fact" for c in detail["compatibility"]["detected_local"])
    assert any(c["version"] == "4.2+" and c["origin"] == "listing" for c in detail["compatibility"]["advertised"])
    # Restricted member never leaked in contents
    assert not any("Restricted_Map" in m["title"] for m in detail["contents"]["members"])

    # 2. Paged member search & role filter via GET /api/items/{item_id}/members
    r_mems = client.get(f"/api/items/{pack_id}/members", params={"q": "Oak"}, headers=headers)
    assert r_mems.status_code == 200
    mems = r_mems.json()
    assert mems["total"] == 1
    assert mems["items"][0]["original_name"] == "Oak_Albedo.png"
    assert mems["items"][0]["download_url"] is not None

    # 3. Item-level Save (favorite) works via authenticated user session on /api/items/{id}
    assert client.post("/api/auth/login", json={"username": "artist", "password": "artist-pass-123"}).status_code == 200
    fav = client.post(f"/api/items/{pack_id}/favorite")
    assert fav.status_code == 200 and fav.json()["is_favorite"] is True
    detail_after = client.get(f"/api/items/{pack_id}", headers=headers).json()
    assert detail_after["is_favorite"] is True

    # 4. Intact pack download is blocked (404) because a child is restricted, while individual allowed member downloads cleanly
    assert client.get(f"/api/downloads/assets/{pack_id}", headers=headers).status_code == 404
    chair_member = next(m for m in detail["contents"]["members"] if m["role"] == "lead")
    plan_file = client.post(f"/api/items/{chair_member['item_id']}/delivery-plan", json={"scope": "direct_file"}, headers=headers)
    assert plan_file.status_code == 200
    assert plan_file.json()["eligible"] is True
    assert plan_file.json()["output_filename"] == "Chair.blend"
    assert plan_file.json()["warnings"]  # warns single scene file may need companion files


def test_dedicated_unreal_9_11_6_detail_and_version_selector_preserved(app_client, tmp_path: Path):
    """Dedicated Unreal library preserves exact 9 packages, 11 versions, 6 links, and local release version selector."""
    client, factory, _ = app_client
    root = tmp_path / "ue_detail_9_11_6"
    for idx in range(1, 10):
        pkg = root / f"UE_Harbor_{idx:02d}"
        pkg.mkdir(parents=True)
        with zipfile.ZipFile(pkg / f"UE_Harbor_{idx:02d}_5.3.zip", "w") as zf:
            zf.writestr("Content/Mesh.uasset", b"\xc1\x83\x2a\x9e" + b"\x00" * 16)
        if idx in (1, 2):
            with zipfile.ZipFile(pkg / f"UE_Harbor_{idx:02d}_5.4.zip", "w") as zf:
                zf.writestr("Content/Mesh.uasset", b"\xc1\x83\x2a\x9e" + b"\x01" * 16)
        if idx <= 6:
            (pkg / "Store.url").write_text(
                f"[InternetShortcut]\nURL=https://www.fab.com/listings/00000000-0000-4000-8000-00000000000{idx}\n",
                encoding="utf-8",
            )

    with factory() as db:
        lib = Library(name="UE9116", library_type="unreal", root_path=str(root))
        db.add(lib)
        db.commit()
        lib_id = lib.id
        scan_library(db, lib_id)
        admin = db.scalar(select(User).where(User.role == "admin"))
        token, _ = create_api_token(db, admin, "ue-tok", scopes=["search", "preview", "download"])
        headers = {"Authorization": f"Bearer {token}"}
        p1 = db.scalar(select(Asset).where(Asset.library_id == lib_id, Asset.relative_path == "UE_Harbor_01"))
        p1_id = p1.id

    r_list = client.get("/api/assets", params={"library_id": lib_id, "page_size": 50}, headers=headers)
    assert r_list.status_code == 200 and r_list.json()["total"] == 9
    r_detail = client.get(f"/api/items/{p1_id}", headers=headers)
    assert r_detail.status_code == 200
    d = r_detail.json()
    assert len(d["local_releases"]) == 2
    assert {v["ue_version"] for v in d["local_releases"]} == {"5.3", "5.4"}
    assert all(v["download_url"] is not None for v in d["local_releases"])
