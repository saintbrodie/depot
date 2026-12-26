"""Phase 4 Gate tests: 9-discipline product acceptance matrix, result modes, >1000 hits, cursor exhaustion, and wire budgets."""

from __future__ import annotations

import hashlib
import io
import json
import struct
import wave
import zipfile
from pathlib import Path

from PIL import Image
from sqlalchemy import select

from app.core.security import create_api_token
from app.mcp_server.server import invoke_tool
from app.models.asset import Asset
from app.models.catalog import CatalogLibraryGrant, CatalogLibraryPolicy, CatalogOccurrence
from app.models.library import Library
from app.models.user import User
from app.services.catalog import apply_group_decision
from app.services.indexer import scan_library
from app.services.search import sync_asset_fts


def _write_png(path: Path, color: tuple[int, int, int] = (90, 140, 190)) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (32, 32), color=color).save(path, format="PNG")


def _write_wav(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(8000)
        wf.writeframes(struct.pack("<100h", *([0] * 100)))


def _snapshot_tree(root: Path) -> dict[str, tuple[str, int]]:
    out: dict[str, tuple[str, int]] = {}
    for p in sorted(root.rglob("*")):
        if p.is_file():
            st = p.stat()
            out[p.relative_to(root).as_posix()] = (hashlib.sha256(p.read_bytes()).hexdigest(), st.st_mtime_ns)
    return out


def _build_nine_discipline_fixture(root: Path) -> None:
    """Create synthetic products for all 9 disciplines + distractors + sidecars + loose copies + restricted sibling."""
    # 1. Unreal (mixed inventory pack with PierLamp.uasset + local product manifest)
    ue_pack = root / "UnrealPacks" / "Rainy Harbor Environment"
    (ue_pack / "Props").mkdir(parents=True)
    (ue_pack / "product.json").write_text(
        json.dumps({"product_id": "ue-harbor-01", "publisher": "HarborWorks", "description": "Rainy harbor environment kit"}),
        encoding="utf-8",
    )
    (ue_pack / "Props" / "PierLamp.uasset").write_bytes(b"\xc1\x83\x2a\x9e" + b"\x00" * 32)
    (ue_pack / "Props" / "SecretBunker.uasset").write_bytes(b"\xc1\x83\x2a\x9e" + b"\x01" * 32)
    (ue_pack / "Store.url").write_text(
        "[InternetShortcut]\nURL=https://www.fab.com/listings/aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee\n",
        encoding="utf-8",
    )

    # 2. Unity (Assets/ + ProjectSettings/)
    unity = root / "Unity" / "Modular Village Kit"
    (unity / "Assets" / "Models").mkdir(parents=True)
    (unity / "ProjectSettings").mkdir(parents=True)
    (unity / "ProjectSettings" / "ProjectVersion.txt").write_text("m_EditorVersion: 6000.0.23f1\n", encoding="utf-8")
    (unity / "Assets" / "Models" / "HouseDoor.fbx").write_bytes(b"Kaydara FBX Binary  \x00\x1a\x00")
    (unity / "README.md").write_text("# Modular Village Kit\nModular medieval village buildings for Unity.\n", encoding="utf-8")

    # 3. Adobe (.aep + Footage/)
    adobe = root / "Adobe" / "Broadcast Title Template"
    (adobe / "Footage").mkdir(parents=True)
    (adobe / "LowerThird.aep").write_bytes(b"RIFX" + b"\x00" * 48)
    _write_png(adobe / "Footage" / "title_bg.png")

    # 4. DaVinci Resolve (.drp + Media/)
    resolve = root / "Resolve" / "Documentary Grade Project"
    (resolve / "Media").mkdir(parents=True)
    (resolve / "InterviewGrade.drp").write_bytes(b"PK\x03\x04" + b"\x00" * 32)
    (resolve / "Media" / "interview_clip.mov").write_bytes(b"\x00\x00\x00\x18ftypqt  " + b"\x00" * 32)

    # 5. Blender (Chair.blend + textures/)
    blender = root / "Blender" / "Studio Furniture Collection"
    (blender / "textures").mkdir(parents=True)
    (blender / "Chair.blend").write_bytes(b"BLENDER-v305" + b"\x00" * 32)
    _write_png(blender / "textures" / "fabric_albedo.png")
    (blender / "README.md").write_text("# Studio Furniture Collection\nClean studio furniture assets.\n", encoding="utf-8")

    # 6. Stock footage (manifest pack with Ridge_0142.mov)
    footage = root / "StockFootage" / "Alpine Aerial Footage Collection"
    footage.mkdir(parents=True)
    (footage / "product.json").write_text(
        json.dumps({"product_id": "alpine-01", "publisher": "PeakCinema", "description": "Alpine aerial footage collection"}),
        encoding="utf-8",
    )
    (footage / "Ridge_0142.mov").write_bytes(b"\x00\x00\x00\x18ftypqt  " + b"\x00" * 48)
    (footage / "Valley_0143.mov").write_bytes(b"\x00\x00\x00\x18ftypqt  " + b"\x00" * 48)

    # 7. Audio (manifest pack with RainLoop.wav)
    audio = root / "Audio" / "Forest Ambience Pack"
    audio.mkdir(parents=True)
    (audio / "product.json").write_text(
        json.dumps({"product_id": "forest-sfx-01", "publisher": "FieldTone", "description": "Forest ambience pack"}),
        encoding="utf-8",
    )
    _write_wav(audio / "RainLoop.wav")
    _write_wav(audio / "WindLoop.wav")

    # 8. Textures & materials (PBR pack with common base Oak + Oak_Roughness.png)
    pbr = root / "Materials" / "Oak Floor Materials"
    _write_png(pbr / "Oak_Albedo.png", color=(150, 100, 60))
    _write_png(pbr / "Oak_Roughness.png", color=(120, 120, 120))
    _write_png(pbr / "Oak_Normal.png", color=(128, 128, 255))

    # 9. 3D Models (manifest pack with Barrel.fbx, zero public metadata / links)
    models = root / "Models" / "Industrial Props Pack"
    models.mkdir(parents=True)
    (models / "product.json").write_text(
        json.dumps({"product_id": "ind-props-01", "description": "Industrial props pack for staging"}),
        encoding="utf-8",
    )
    (models / "Barrel.fbx").write_bytes(b"Kaydara FBX Binary  \x00\x1a\x00")
    (models / "Crate.fbx").write_bytes(b"Kaydara FBX Binary  \x00\x1a\x00")

    # Loose standalone non-product file & similarly named distractor
    _write_png(root / "Loose" / "standalone_sketch.png")
    distractor = root / "Distractors" / "Harbor Notes Doc"
    distractor.mkdir(parents=True)
    (distractor / "harbor_notes.txt").write_text("unrelated harbor notes", encoding="utf-8")


def test_nine_discipline_product_acceptance_matrix(app_client, tmp_path: Path):
    """All 9 disciplines pass broad product query, exact member filename, modes, sidecars, ACLs, and REST/MCP parity."""
    client, factory, _ = app_client
    root = tmp_path / "matrix_lib"
    _build_nine_discipline_fixture(root)
    before_snap = _snapshot_tree(root)

    with factory() as db:
        lib = Library(name="NineDiscipline", library_type="automatic", root_path=str(root))
        db.add(lib)
        db.commit()
        lib_id = lib.id
        scan_library(db, lib_id)

        # Restrict SecretBunker.uasset inside Rainy Harbor Environment (denied sibling!)
        secret = db.scalar(
            select(Asset).where(
                Asset.library_id == lib_id,
                Asset.relative_path == "UnrealPacks/Rainy Harbor Environment/Props/SecretBunker.uasset",
            )
        )
        assert secret is not None
        db.get(CatalogOccurrence, secret.id).allowed_operations_json = json.dumps([])
        db.commit()

        artist = db.scalar(select(User).where(User.username == "artist"))
        token, _ = create_api_token(db, artist, "matrix-tok", scopes=["search", "preview", "download"])
        headers = {"Authorization": f"Bearer {token}"}

    # 1. All 9 broad queries -> intended product leads combined results & zero incidental sidecars!
    matrix_cases = [
        ("Rainy harbor environment", "Rainy Harbor Environment", "PierLamp.uasset"),
        ("Modular village kit", "Modular Village Kit", "HouseDoor.fbx"),
        ("Broadcast title template", "Broadcast Title Template", "LowerThird.aep"),
        ("Documentary grade project", "Documentary Grade Project", "InterviewGrade.drp"),
        ("Studio furniture collection", "Studio Furniture Collection", "Chair.blend"),
        ("Alpine aerial footage collection", "Alpine Aerial Footage Collection", "Ridge_0142.mov"),
        ("Forest ambience pack", "Forest Ambience Pack", "RainLoop.wav"),
        ("Oak floor materials", "Oak Floor Materials", "Oak_Roughness.png"),
        ("Industrial props pack", "Industrial Props Pack", "Barrel.fbx"),
    ]

    for broad_q, expected_pack_title, exact_member_name in matrix_cases:
        # Broad query in combined mode -> intended product leads
        r_broad = client.get("/api/assets", params={"library_id": lib_id, "q": broad_q, "result_mode": "combined"}, headers=headers)
        assert r_broad.status_code == 200, broad_q
        items = r_broad.json()["items"]
        assert items, f"No results for {broad_q}"
        assert items[0]["title"].casefold() == expected_pack_title.casefold(), (
            f"For {broad_q!r}, expected {expected_pack_title!r} first, got {items[0]['title']!r}"
        )
        assert items[0]["result_kind"] == "pack"
        if expected_pack_title in {"Modular Village Kit", "Oak Floor Materials"}:
            detail = client.get(f"/api/items/{items[0]['id']}", headers=headers)
            assert detail.status_code == 200, detail.text
            compatibility = detail.json()["compatibility"]
            assert compatibility["dependency_status"] == "unknown"
            if expected_pack_title == "Modular Village Kit":
                assert compatibility["detected_local"] == [{
                    "application": "unity", "version": "6000.0.23f1", "origin": "local_fact",
                    "evidence": "Unity ProjectSettings/ProjectVersion.txt",
                }]
            else:
                assert compatibility["detected_local"] == []
                assert any(hint["application"] == "blender" and hint["origin"] == "inferred"
                           for hint in compatibility["inferred_local"])
        # No incidental sidecars in broad results
        assert not any(it["original_name"].casefold() in ("readme.md", "product.json", "store.url") for it in items)
        # Restricted sibling NEVER leaks in results or matching_members!
        assert not any("SecretBunker" in it["original_name"] for it in items)
        for it in items:
            assert not any("SecretBunker" in m["original_name"] for m in it.get("matching_members", []))

        # Exact member filename -> leads #1 with permitted parent_context!
        r_exact = client.get("/api/assets", params={"library_id": lib_id, "q": exact_member_name, "result_mode": "combined"}, headers=headers)
        assert r_exact.status_code == 200, exact_member_name
        exact_items = r_exact.json()["items"]
        assert exact_items, f"No results for {exact_member_name}"
        assert exact_items[0]["original_name"] == exact_member_name, (
            f"For {exact_member_name!r}, expected lead match, got {exact_items[0]['original_name']!r}"
        )
        assert exact_items[0]["parent_context"] is not None
        assert exact_items[0]["parent_context"]["title"].casefold() == expected_pack_title.casefold()

    # 2. Targeted component query surfaces useful leaf ("oak roughness texture" -> Oak_Roughness.png)
    r_comp = client.get("/api/assets", params={"library_id": lib_id, "q": "oak roughness texture"}, headers=headers)
    assert r_comp.status_code == 200
    assert r_comp.json()["items"][0]["original_name"] == "Oak_Roughness.png"

    # 3. Packs mode excludes standalone loose non-product; Files mode excludes directory pack wrappers
    r_packs = client.get("/api/assets", params={"library_id": lib_id, "result_mode": "packs", "page_size": 100}, headers=headers)
    assert r_packs.status_code == 200
    pack_names = {it["original_name"] for it in r_packs.json()["items"]}
    assert "standalone_sketch.png" not in pack_names
    assert "Modular Village Kit" in pack_names

    r_files = client.get("/api/assets", params={"library_id": lib_id, "result_mode": "files", "page_size": 100}, headers=headers)
    assert r_files.status_code == 200
    file_names = {it["original_name"] for it in r_files.json()["items"]}
    assert "Chair.blend" in file_names
    assert "Oak_Roughness.png" in file_names
    assert "Studio Furniture Collection" not in file_names

    # 4. Explicit exact sidecar request succeeds
    r_sidecar = client.get("/api/assets", params={"library_id": lib_id, "q": "README.md"}, headers=headers)
    assert r_sidecar.status_code == 200
    assert any(it["original_name"] == "README.md" for it in r_sidecar.json()["items"])

    # 5. REST vs MCP parity under the same principal and token
    rest_ctx = client.post(
        "/api/search/context",
        json={"query": "Studio furniture collection", "library_id": lib_id, "result_mode": "combined", "mode": "keyword"},
        headers=headers,
    )
    assert rest_ctx.status_code == 200
    with factory() as db:
        mcp_ctx = invoke_tool(
            db,
            "search_asset_context",
            {"query": "Studio furniture collection", "library_id": lib_id, "result_mode": "combined", "mode": "keyword"},
            api_token=token,
        )
    assert [c["id"] for c in rest_ctx.json()["candidates"]] == [c["id"] for c in mcp_ctx["candidates"]]

    # 6. Restricted parent omits parent_context completely on visible member!
    with factory() as db:
        blend_pack = db.scalar(select(Asset).where(Asset.library_id == lib_id, Asset.relative_path == "Blender/Studio Furniture Collection"))
        db.get(CatalogOccurrence, blend_pack.id).allowed_operations_json = json.dumps([])
        db.commit()
    r_hidden_parent = client.get("/api/assets", params={"library_id": lib_id, "q": "Chair.blend"}, headers=headers)
    assert r_hidden_parent.status_code == 200
    # Because Chair.blend is physically under the denied directory, alias-denial may also restrict it; either way
    # zero denied parent title may ever leak in parent_context!
    for it in r_hidden_parent.json()["items"]:
        if it.get("parent_context"):
            assert it["parent_context"]["title"] != "Studio Furniture Collection"

    # Source tree remained 100% unchanged!
    assert _snapshot_tree(root) == before_snap


def test_over_1000_keyword_hits_200_item_cursor_exhaustion_stale_cursor_and_wire_budget(app_client, tmp_path: Path):
    """Removes 1,000-hit ceiling; exhausts 200 items exactly once; stale cursor -> 409; tight wire budget -> budget_too_small."""
    client, factory, _ = app_client
    root = tmp_path / "scale_search_lib"
    root.mkdir()

    with factory() as db:
        lib = Library(name="ScaleSearch", library_type="automatic", root_path=str(root), health_status="online")
        db.add(lib)
        db.flush()
        lib_id = lib.id
        # Seed 1,050 searchable assets sharing keyword "cobalt" (no NAS I/O needed)
        assets = []
        for idx in range(1050):
            a = Asset(
                library_id=lib_id,
                relative_path=f"stock/cobalt_clip_{idx:04d}.mov",
                title=f"Cobalt Aerial Clip {idx:04d}",
                original_name=f"cobalt_clip_{idx:04d}.mov",
                slug=f"cobalt-clip-{idx:04d}",
                package_format="mov",
                total_size_bytes=1024 + idx,
                content_fingerprint=f"rev-{idx}",
                availability_status="available",
            )
            assets.append(a)
        db.add_all(assets)
        db.flush()
        for a in assets:
            sync_asset_fts(db, a.id, is_new=True, asset=a, cat_name="Motion")
        db.commit()

        admin = db.scalar(select(User).where(User.role == "admin"))
        token, _ = create_api_token(db, admin, "scale-tok", scopes=["search", "preview", "download"])
        headers = {"Authorization": f"Bearer {token}"}

    # 1. >1,000 keyword hits returns exact total 1,050 (no 1,000 ceiling!)
    r1 = client.get("/api/assets", params={"library_id": lib_id, "q": "cobalt", "page_size": 100}, headers=headers)
    assert r1.status_code == 200
    body1 = r1.json()
    assert body1["total"] == 1050
    cursor1 = body1["next_cursor"]
    assert cursor1 is not None

    # 2. Mismatched filter/mode on cursor returns 409 restart_required
    r_bad = client.get(
        "/api/assets",
        params={"library_id": lib_id, "q": "cobalt", "result_mode": "files", "cursor": cursor1},
        headers=headers,
    )
    assert r_bad.status_code == 409

    # 3. Exhaust 200+ items via POST /api/search/context at 24/page (crossing page 6 / offset 120!)
    seen_ids: list[str] = []
    ctx_cursor: str | None = None
    for page_idx in range(10):
        resp = client.post(
            "/api/search/context",
            json={
                "query": "cobalt",
                "library_id": lib_id,
                "mode": "keyword",
                "limit": 24,
                "max_bytes": 32768,
                "cursor": ctx_cursor,
            },
            headers=headers,
        )
        assert resp.status_code == 200, f"Failed on page {page_idx}"
        assert len(resp.content) <= 32768
        data = resp.json()
        assert data["returned"] > 0
        seen_ids.extend(c["id"] for c in data["candidates"])
        ctx_cursor = data["next_cursor"]
        assert ctx_cursor is not None
    # 10 pages * 24 = 240 unique items (well past old 120 ceiling!) with zero duplicates
    assert len(seen_ids) == 240
    assert len(set(seen_ids)) == 240

    # 4. Tiny byte budget (512 bytes) returns terminal budget_too_small with minimum_bytes and no cursor
    r_tiny = client.post(
        "/api/search/context",
        json={"query": "cobalt", "library_id": lib_id, "mode": "keyword", "limit": 8, "max_bytes": 512},
        headers=headers,
    )
    assert r_tiny.status_code == 200
    tiny = r_tiny.json()
    assert tiny["truncation_reason"] == "budget_too_small"
    assert tiny["minimum_bytes"] > 512
    assert tiny["next_cursor"] is None
    assert tiny["candidates"] == []
