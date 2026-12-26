"""Phase 3 Gate tests: inventory before grouping, virtual sequences, local product observation, and unified delivery."""

from __future__ import annotations

import hashlib
import io
import json
import os
import shutil
import zipfile
from collections import namedtuple
from pathlib import Path

import pytest
from PIL import Image
from sqlalchemy import select

from app.core.security import create_api_token
from app.models.asset import Asset
from app.models.catalog import (
    CatalogGroup,
    CatalogItem,
    CatalogMembership,
    CatalogOccurrence,
    CatalogProductField,
    CatalogProductSource,
    DeliveryManifest,
    DeliveryMember,
)
from app.models.job import DownloadHistory
from app.models.library import Library
from app.models.taxonomy import Favorite
from app.models.user import User
from app.services.catalog import apply_group_decision, build_product_detail
from app.services.delivery import DeliveryError, execute_delivery_plan, plan_item_delivery
from app.services.indexer import scan_library


def _write_png(path: Path, color: tuple[int, int, int] = (40, 120, 220)) -> bytes:
    path.parent.mkdir(parents=True, exist_ok=True)
    buf = io.BytesIO()
    Image.new("RGB", (32, 32), color=color).save(buf, format="PNG")
    raw = buf.getvalue()
    path.write_bytes(raw)
    return raw


def _snapshot_tree(root: Path) -> dict[str, tuple[str, int]]:
    snap: dict[str, tuple[str, int]] = {}
    for p in sorted(root.rglob("*")):
        if p.is_file():
            rel = p.relative_to(root).as_posix()
            st = p.stat()
            snap[rel] = (hashlib.sha256(p.read_bytes()).hexdigest(), st.st_mtime_ns)
    return snap


def test_virtual_sequence_7_to_8_to_10_delivery_stale_plan_and_split(app_client, tmp_path: Path):
    """Frames keep stable IDs across 7->8->10; virtual sequence delivers exact 8/10 frames; stale plan -> 409; split -> 422."""
    client, factory, _ = app_client
    root = tmp_path / "seq_delivery_lib"
    seq_dir = root / "Renders" / "Explosion"

    # 1. Start with 7 frames -> individual physical assets, zero virtual sequence
    frame_bytes: dict[str, bytes] = {}
    for i in range(1, 8):
        name = f"boom_{i:04d}.png"
        frame_bytes[name] = _write_png(seq_dir / name, color=(i * 20, 40, 80))

    with factory() as db:
        lib = Library(name="VFXSeq", library_type="automatic", root_path=str(root))
        db.add(lib)
        db.commit()
        lib_id = lib.id
        admin = db.scalar(select(User).where(User.role == "admin"))
        token, _ = create_api_token(db, admin, "seq-dl", scopes=["search", "preview", "download", "export", "admin"])
        headers = {"Authorization": f"Bearer {token}"}
        scan_library(db, lib_id)

        f1 = db.scalar(select(Asset).where(Asset.library_id == lib_id, Asset.relative_path == "Renders/Explosion/boom_0001.png"))
        assert f1 is not None
        f1_id = f1.id
        f1_kind = db.get(CatalogItem, f1_id).kind
        db.add(Favorite(user_id=admin.id, item_id=f1_id, asset_id=f1_id))
        db.commit()
        assert db.scalars(select(CatalogGroup).where(CatalogGroup.library_id == lib_id, CatalogGroup.group_kind == "sequence")).all() == []

    # 2. Add frame 8 -> virtual sequence appears with exact 8 frames; frame 1 ID, kind & favorite unchanged!
    frame_bytes["boom_0008.png"] = _write_png(seq_dir / "boom_0008.png", color=(160, 40, 80))
    with factory() as db:
        scan_library(db, lib_id)
        assert db.get(Asset, f1_id) is not None
        assert db.get(CatalogItem, f1_id).kind == f1_kind
        assert db.scalar(select(Favorite).where(Favorite.item_id == f1_id)) is not None

        seq_grp = db.scalar(select(CatalogGroup).where(CatalogGroup.library_id == lib_id, CatalogGroup.group_kind == "sequence"))
        assert seq_grp is not None
        seq_item_id = seq_grp.item_id
        assert db.get(CatalogItem, seq_item_id).asset_id is None

    # 3. Plan & deliver 8-frame sequence via POST /api/items/{id}/delivery-plan and /deliver
    plan8 = client.post(f"/api/items/{seq_item_id}/delivery-plan", json={"scope": "virtual_sequence"}, headers=headers)
    assert plan8.status_code == 200
    p8 = plan8.json()
    assert p8["eligible"] is True
    assert p8["member_count"] == 8
    assert p8["output_type"] == "zip"
    assert [e["output_name"] for e in p8["entries"]] == [f"boom_{i:04d}.png" for i in range(1, 9)]
    rev8 = p8["selection_revision"]

    dl8 = client.post(
        f"/api/items/{seq_item_id}/deliver",
        json={"scope": "virtual_sequence", "selection_revision": rev8},
        headers=headers,
    )
    assert dl8.status_code == 200
    assert dl8.headers["x-depot-delivery-scope"] == "virtual_sequence"
    manifest8_id = dl8.headers["x-depot-manifest-id"]
    with zipfile.ZipFile(io.BytesIO(dl8.content), "r") as zf:
        assert zf.namelist() == [f"boom_{i:04d}.png" for i in range(1, 9)]
        for name in zf.namelist():
            assert zf.read(name) == frame_bytes[name]

    with factory() as db:
        m8 = db.get(DeliveryManifest, manifest8_id)
        assert m8 is not None and m8.status == "completed" and m8.member_count == 8
        mems8 = db.scalars(select(DeliveryMember).where(DeliveryMember.manifest_id == manifest8_id)).all()
        assert len(mems8) == 8 and all(len(m.sha256 or "") == 64 for m in mems8)
        dh = db.scalar(select(DownloadHistory).where(DownloadHistory.manifest_id == manifest8_id))
        assert dh is not None and dh.item_id == seq_item_id and dh.asset_id is None

    # 4. Grow to 10 frames -> same virtual sequence UUID; stale 8-frame selection_revision returns 409!
    for i in (9, 10):
        name = f"boom_{i:04d}.png"
        frame_bytes[name] = _write_png(seq_dir / name, color=(i * 20, 40, 80))
    with factory() as db:
        scan_library(db, lib_id)
        seq_grp2 = db.scalar(select(CatalogGroup).where(CatalogGroup.library_id == lib_id, CatalogGroup.group_kind == "sequence"))
        assert seq_grp2.item_id == seq_item_id  # identical stable sequence UUID!

    stale_resp = client.post(
        f"/api/items/{seq_item_id}/deliver",
        json={"scope": "virtual_sequence", "selection_revision": rev8},
        headers=headers,
    )
    assert stale_resp.status_code == 409

    # Fresh 10-frame plan succeeds and delivers exact 10 frames
    plan10 = client.post(f"/api/items/{seq_item_id}/delivery-plan", json={"scope": "virtual_sequence"}, headers=headers)
    assert plan10.status_code == 200 and plan10.json()["member_count"] == 10
    dl10 = client.post(
        f"/api/items/{seq_item_id}/deliver",
        json={"scope": "virtual_sequence", "selection_revision": plan10.json()["selection_revision"]},
        headers=headers,
    )
    assert dl10.status_code == 200
    with zipfile.ZipFile(io.BytesIO(dl10.content), "r") as zf:
        assert zf.namelist() == [f"boom_{i:04d}.png" for i in range(1, 11)]

    # 5. Split sequence (`show_separately`) -> sequence delivery refuses 422, individual frame still downloads, rescan preserves split
    with factory() as db:
        admin = db.scalar(select(User).where(User.role == "admin"))
        apply_group_decision(db, seq_item_id, actor_id=admin.id, action="show_separately", reason="Edit frames solo")
        db.commit()
        scan_library(db, lib_id)

    plan_split = client.post(f"/api/items/{seq_item_id}/delivery-plan", json={"scope": "virtual_sequence"}, headers=headers)
    assert plan_split.status_code == 200
    assert plan_split.json()["eligible"] is False
    assert plan_split.json()["blocker_status"] == 422
    assert client.get(f"/api/downloads/assets/{f1_id}", headers=headers).status_code == 200


def test_multipart_complete_vs_incomplete_and_range_if_range(app_client, tmp_path: Path):
    """Complete multipart set packages all parts unmodified; missing part -> 422; Range + If-Range works."""
    client, factory, _ = app_client
    root = tmp_path / "mp_lib"
    mp_dir = root / "Archives"
    mp_dir.mkdir(parents=True)
    p1 = mp_dir / "CityPack.zip.001"
    p2 = mp_dir / "CityPack.zip.002"
    p3 = mp_dir / "CityPack.zip.003"
    p1.write_bytes(b"PART-ONE-BYTES-0001")
    p2.write_bytes(b"PART-TWO-BYTES-0002")
    p3.write_bytes(b"PART-THREE-BYTES-03")
    solo = root / "Solo.bin"
    solo.write_bytes(b"0123456789ABCDEF")
    before_snap = _snapshot_tree(root)

    with factory() as db:
        lib = Library(name="MPLib", library_type="automatic", root_path=str(root))
        db.add(lib)
        db.commit()
        lib_id = lib.id
        admin = db.scalar(select(User).where(User.role == "admin"))
        token, _ = create_api_token(db, admin, "mp-tok", scopes=["search", "preview", "download", "export", "admin"])
        headers = {"Authorization": f"Bearer {token}"}
        scan_library(db, lib_id)

        mp_asset = db.scalar(select(Asset).where(Asset.library_id == lib_id, Asset.relative_path == "Archives/CityPack.zip.001"))
        solo_asset = db.scalar(select(Asset).where(Asset.library_id == lib_id, Asset.relative_path == "Solo.bin"))
        assert mp_asset is not None and solo_asset is not None
        mp_id, solo_id = mp_asset.id, solo_asset.id

    # Legacy single-file download still refuses part-1 multipart with 422
    assert client.get(f"/api/downloads/assets/{mp_id}", headers=headers).status_code == 422

    # Unified delivery-plan packages ALL 3 parts unmodified into a verified ZIP
    plan = client.post(f"/api/items/{mp_id}/delivery-plan", json={"scope": "multipart_set"}, headers=headers)
    assert plan.status_code == 200 and plan.json()["eligible"] is True
    assert plan.json()["member_count"] == 3
    dl = client.post(
        f"/api/items/{mp_id}/deliver",
        json={"scope": "multipart_set", "selection_revision": plan.json()["selection_revision"]},
        headers=headers,
    )
    assert dl.status_code == 200
    with zipfile.ZipFile(io.BytesIO(dl.content), "r") as zf:
        assert zf.namelist() == ["CityPack.zip.001", "CityPack.zip.002", "CityPack.zip.003"]
        assert zf.read("CityPack.zip.001") == b"PART-ONE-BYTES-0001"
        assert zf.read("CityPack.zip.002") == b"PART-TWO-BYTES-0002"
        assert zf.read("CityPack.zip.003") == b"PART-THREE-BYTES-03"

    # Direct file Range + If-Range verification
    full_dl = client.get(f"/api/downloads/assets/{solo_id}", headers=headers)
    assert full_dl.status_code == 200 and full_dl.content == b"0123456789ABCDEF"
    etag = full_dl.headers["etag"]
    part_ok = client.get(
        f"/api/downloads/assets/{solo_id}",
        headers={**headers, "Range": "bytes=4-9", "If-Range": etag},
    )
    assert part_ok.status_code == 206 and part_ok.content == b"456789"
    # Mismatched If-Range falls back safely to full 200 representation (never corrupt slice)
    part_stale = client.get(
        f"/api/downloads/assets/{solo_id}",
        headers={**headers, "Range": "bytes=4-9", "If-Range": '"stale-etag"'},
    )
    assert part_stale.status_code == 200 and part_stale.content == b"0123456789ABCDEF"

    # Source tree remained 100% read-only before removing part 3
    assert _snapshot_tree(root) == before_snap

    # Remove part 3 -> multipart delivery plan fails closed with 422!
    p3.unlink()
    plan_inc = client.post(f"/api/items/{mp_id}/delivery-plan", json={"scope": "multipart_set"}, headers=headers)
    assert plan_inc.status_code == 200
    assert plan_inc.json()["eligible"] is False
    assert plan_inc.json()["blocker_status"] == 422


def test_local_product_observation_pbr_common_base_and_approved_subset_isolation(app_client, tmp_path: Path, monkeypatch):
    """PBR requires common base; local docs/shortcuts observed offline; approved subset ignores new companions; low disk -> 503."""
    client, factory, _ = app_client
    root = tmp_path / "product_obs_lib"

    # 1. Blender pack with companion textures, README, product.json, and .url shortcut (zero network calls!)
    scene = root / "Scene"
    (scene / "textures").mkdir(parents=True)
    (scene / "chair.blend").write_bytes(b"BLENDER-chair-v1")
    _write_png(scene / "textures" / "wood.png", color=(120, 80, 40))
    cover = scene / "preview.png"
    _write_png(cover, color=(200, 150, 90))
    (scene / "README.md").write_text("# Studio Chair Scene\nHandcrafted oak chair for Blender.\n", encoding="utf-8")
    (scene / "product.json").write_text(
        json.dumps({"product_id": "studio-chair-001", "publisher": "Nordic Forge", "license": "CC-BY-4.0"}),
        encoding="utf-8",
    )
    (scene / "Store.url").write_text(
        "[InternetShortcut]\nURL=https://polyhaven.com/a/studio_chair_01\n", encoding="utf-8"
    )

    # 2. Mixed PBR folder with DIFFERENT base stems -> MUST NOT collapse into one material pack
    mixed_pbr = root / "MixedMaps"
    _write_png(mixed_pbr / "Brick_Albedo.png")
    _write_png(mixed_pbr / "Metal_Normal.png")

    # 3. Coherent PBR folder with SAME base stem -> forms PBR material pack AND keeps individual maps indexed
    oak_pbr = root / "OakFloor"
    _write_png(oak_pbr / "Oak_Albedo.png")
    _write_png(oak_pbr / "Oak_Roughness.png")
    _write_png(oak_pbr / "Oak_Normal.png")

    with factory() as db:
        lib = Library(name="ObsLib", library_type="automatic", root_path=str(root))
        db.add(lib)
        db.commit()
        lib_id = lib.id
        admin = db.scalar(select(User).where(User.role == "admin"))
        token, _ = create_api_token(db, admin, "obs-tok", scopes=["search", "preview", "download", "export", "admin"])
        headers = {"Authorization": f"Bearer {token}"}
        scan_library(db, lib_id)

        scene_asset = db.scalar(select(Asset).where(Asset.library_id == lib_id, Asset.relative_path == "Scene"))
        chair_asset = db.scalar(select(Asset).where(Asset.library_id == lib_id, Asset.relative_path == "Scene/chair.blend"))
        wood_asset = db.scalar(select(Asset).where(Asset.library_id == lib_id, Asset.relative_path == "Scene/textures/wood.png"))
        assert scene_asset is not None and chair_asset is not None and wood_asset is not None
        assert scene_asset.publisher == "Nordic Forge"

        # MixedMaps did NOT collapse into a single PBR material pack; OakFloor DID and kept Oak_Roughness.png indexed!
        assert db.scalar(select(Asset).where(Asset.library_id == lib_id, Asset.relative_path == "MixedMaps")) is None
        assert db.scalar(select(Asset).where(Asset.library_id == lib_id, Asset.relative_path == "OakFloor")) is not None
        assert db.scalar(select(Asset).where(Asset.library_id == lib_id, Asset.relative_path == "OakFloor/Oak_Roughness.png")) is not None

        # ProductDetail works offline with local evidence, sources, and members; removing cover leaves product usable!
        detail = build_product_detail(db, scene_asset.id, admin)
        assert detail["original_publisher"] == "Nordic Forge"
        assert any(s["provider_key"] == "polyhaven" and s["external_id"] == "studio_chair_01" for s in detail["sources"])
        assert any(m["title"] == "chair" or m["member_key"] == "" for m in detail["contents"]["members"])
        scene_id, chair_id = scene_asset.id, chair_asset.id

    # Approve folder subset with ONLY chair.blend; then add a brand-new companion file -> subset MUST NOT silently grow!
    approve = client.put(
        f"/api/downloads/assets/{scene_id}/bundle-manifest",
        json={"payload_ids": [chair_id], "attribution_ids": []},
        headers=headers,
    )
    assert approve.status_code == 200
    (scene / "surprise_companion.blend").write_bytes(b"UNAPPROVED-COMPANION")
    with factory() as db:
        scan_library(db, lib_id)

    sub_plan = client.post(f"/api/items/{scene_id}/delivery-plan", json={"scope": "approved_subset"}, headers=headers)
    assert sub_plan.status_code == 200
    assert [e["output_name"] for e in sub_plan.json()["entries"]] == ["chair.blend"]

    # Removing cover file + rescan leaves product fully usable
    cover.unlink()
    with factory() as db:
        scan_library(db, lib_id)
        assert build_product_detail(db, scene_id, admin) is not None

    # Low free disk space (<10% reserve) fails closed with 503
    DiskUsage = namedtuple("DiskUsage", ["total", "used", "free"])
    monkeypatch.setattr(shutil, "disk_usage", lambda _p: DiskUsage(total=100_000, used=95_000, free=5_000))
    dl_low = client.post(
        f"/api/items/{scene_id}/deliver",
        json={"scope": "approved_subset", "selection_revision": sub_plan.json()["selection_revision"]},
        headers=headers,
    )
    assert dl_low.status_code == 503


def test_directory_delivery_same_size_preserved_mtime_edit_and_cancellation(app_client, tmp_path: Path):
    """Same-size edit with preserved mtime delivers fresh bytes (no stale cache!); cancellation aborts cleanly."""
    client, factory, _ = app_client
    root = tmp_path / "dir_mut_lib"
    pack = root / "UE_Box"
    (pack / "Content").mkdir(parents=True)
    target = pack / "Content" / "box.uasset"
    target.write_bytes(b"\xc1\x83\x2a\x9eAAAA")
    orig_st = target.stat()

    with factory() as db:
        lib = Library(name="DirMut", library_type="unreal", root_path=str(root))
        db.add(lib)
        db.commit()
        lib_id = lib.id
        admin = db.scalar(select(User).where(User.role == "admin"))
        token, _ = create_api_token(db, admin, "dm-tok", scopes=["search", "preview", "download", "export", "admin"])
        headers = {"Authorization": f"Bearer {token}"}
        scan_library(db, lib_id)
        asset = db.scalar(select(Asset).where(Asset.library_id == lib_id))
        assert asset is not None
        asset_id = asset.id

    # First delivery gets AAAA
    route = f"/api/items/{asset_id}"
    scope = {"scope": "directory_release"}
    initial_plan = client.post(f"{route}/delivery-plan", json=scope, headers=headers)
    old_selection = {**scope, "selection_revision": initial_plan.json()["selection_revision"]}
    r1 = client.post(f"{route}/deliver", json=old_selection, headers=headers)
    assert r1.status_code == 200
    with zipfile.ZipFile(io.BytesIO(r1.content), "r") as zf:
        assert zf.read("UE_Box/Content/box.uasset") == b"\xc1\x83\x2a\x9eAAAA"

    # Mutate nested file to SAME byte length AND restore identical mtime!
    target.write_bytes(b"\xc1\x83\x2a\x9eBBBB")
    os.utime(target, ns=(orig_st.st_atime_ns, orig_st.st_mtime_ns))

    # Next delivery MUST NOT return stale cached AAAA bytes — must return fresh BBBB!
    assert client.post(f"{route}/deliver", json=old_selection, headers=headers).status_code == 409
    current_plan = client.post(f"{route}/delivery-plan", json=scope, headers=headers)
    selection = {**scope, "selection_revision": current_plan.json()["selection_revision"]}
    r2 = client.post(f"{route}/deliver", json=selection, headers=headers)
    assert r2.status_code == 200
    with zipfile.ZipFile(io.BytesIO(r2.content), "r") as zf:
        assert zf.read("UE_Box/Content/box.uasset") == b"\xc1\x83\x2a\x9eBBBB"

    # Cancellation during staging fails closed with 409 and marks manifest cancelled
    with factory() as db:
        admin = db.scalar(select(User).where(User.role == "admin"))
        with pytest.raises(DeliveryError) as exc_info:
            execute_delivery_plan(db, asset_id, admin, scope="directory_release", cancelled=lambda: True)
        assert exc_info.value.status == 409
        cancelled_m = db.scalar(
            select(DeliveryManifest).where(
                DeliveryManifest.item_id == asset_id, DeliveryManifest.status == "cancelled"
            )
        )
        assert cancelled_m is not None
