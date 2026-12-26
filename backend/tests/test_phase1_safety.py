"""Phase 1 gate tests: identity protection, fail-closed delivery, and outbound control enforcement."""

from __future__ import annotations

import io
import json
import zipfile
from pathlib import Path
from uuid import uuid4

import httpx
from PIL import Image
from sqlalchemy import select

from app.core.security import create_api_token
from app.models import Asset, AssetLink, AssetNote, AssetPreview, AssetVersion, Category, Collection, CollectionAsset, Favorite, Library, User
from app.models.ai import AiLibraryPolicy, AiSuggestion, InferenceHost
from app.models.catalog import CatalogGroup, CatalogItem, CatalogOccurrence
from app.models.job import AppSetting
from app.services.enrichment import enrich_asset_sync, enrich_vigilante_from_wikipedia
from app.services.indexer import reindex_single_asset, scan_library
from app.services.inference import dispatch_host_jobs, enqueue_inference_for_library
from app.services.inference_adapters import set_inference_transport_for_tests


def _login(client, username="admin"):
    pw = "test-admin-pass-123" if username == "admin" else "artist-pass-123"
    assert client.post("/api/auth/login", json={"username": username, "password": pw}).status_code == 200


def _write_png(path: Path, color: tuple[int, int, int] = (40, 120, 220)) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (32, 32), color=color).save(path, format="PNG")


def _snapshot(root: Path) -> dict[str, tuple[bytes, int]]:
    return {
        p.relative_to(root).as_posix(): (p.read_bytes(), p.stat().st_mtime_ns)
        for p in root.rglob("*") if p.is_file()
    }


def test_phase1a_frame_growth_7_to_8_to_10_preserves_all_ids_and_curation(app_client, tmp_path: Path):
    client, factory, _ = app_client
    _login(client)
    root = tmp_path / "SeqGrowth"
    renders = root / "Renders"
    for i in range(1, 8):
        _write_png(renders / f"Glow_{i:04d}.png", color=(i * 20, 100, 180))

    resp = client.post("/api/libraries", json={"name": "SeqGrowth", "root_path": str(root), "library_type": "automatic"})
    assert resp.status_code == 201
    lib_id = resp.json()["id"]

    with factory() as db:
        res1 = scan_library(db, lib_id, compute_dir_sizes=False)
        assert res1["status"] == "completed"
        assert res1["discovered"] == 7
        frame1 = db.scalar(select(Asset).where(Asset.library_id == lib_id, Asset.relative_path == "Renders/Glow_0001.png"))
        assert frame1 is not None
        frame1_id = frame1.id
        orig_ids = {
            a.relative_path: (a.id, db.get(CatalogItem, a.id).kind)
            for a in db.scalars(select(Asset).where(Asset.library_id == lib_id)).all()
        }

    # Favorite frame 1, add private note, and add to personal collection
    assert client.post(f"/api/favorites/{frame1_id}").status_code == 200
    assert client.post(f"/api/assets/{frame1_id}/notes", json={"content": "Hero frame 1", "visibility": "private"}).status_code == 201
    col = client.post("/api/collections", json={"name": "Lookbook", "scope": "personal"}).json()
    assert client.post(f"/api/collections/{col['id']}/assets", json={"asset_id": frame1_id}).status_code in (200, 201)

    # Grow 7 -> 8 frames and rescan
    _write_png(renders / "Glow_0008.png", color=(180, 100, 180))
    snap_8 = _snapshot(root)
    with factory() as db:
        res2 = scan_library(db, lib_id, compute_dir_sizes=False)
        assert res2["status"] == "completed"
        assert res2["pruned"] == 0
        after_8 = {
            a.relative_path: (a.id, db.get(CatalogItem, a.id).kind)
            for a in db.scalars(select(Asset).where(Asset.library_id == lib_id)).all()
        }
        for path, expected in orig_ids.items():
            assert after_8[path] == expected
        assert "Renders/Glow_0008.png" in after_8
        assert after_8["Renders/Glow_0008.png"][1] != "image_sequence"
    assert _snapshot(root) == snap_8

    # Grow 8 -> 10 frames and rescan
    _write_png(renders / "Glow_0009.png", color=(200, 100, 180))
    _write_png(renders / "Glow_0010.png", color=(220, 100, 180))
    snap_10 = _snapshot(root)
    with factory() as db:
        res3 = scan_library(db, lib_id, compute_dir_sizes=False)
        assert res3["status"] == "completed"
        assert res3["pruned"] == 0
        after_10 = {
            a.relative_path: (a.id, db.get(CatalogItem, a.id).kind)
            for a in db.scalars(select(Asset).where(Asset.library_id == lib_id)).all()
        }
        assert len(after_10) == 10
        for path, expected in orig_ids.items():
            assert after_10[path] == expected
    assert _snapshot(root) == snap_10

    # Saved curation on frame 1 is 100% intact
    detail = client.get(f"/api/assets/{frame1_id}")
    assert detail.status_code == 200
    body = detail.json()
    assert body["is_favorite"] is True
    assert any(n["content"] == "Hero frame 1" for n in body["notes"])
    assert any(c["id"] == col["id"] for c in body["collections"])


def test_phase1a_and_1b_legacy_sequence_anchor_preserved_and_download_refused(app_client, tmp_path: Path):
    client, factory, _ = app_client
    _login(client)
    root = tmp_path / "LegacySeq"
    renders = root / "Renders"
    for i in range(1, 9):
        _write_png(renders / f"Glow_{i:04d}.png", color=(i * 25, 80, 140))

    resp = client.post("/api/libraries", json={"name": "LegacySeq", "root_path": str(root), "library_type": "automatic"})
    lib_id = resp.json()["id"]

    # Seed a legacy image_sequence anchor occupying Glow_0005.png (pre-Phase 1 state)
    with factory() as db:
        anchor = Asset(
            id=str(uuid4()),
            library_id=lib_id,
            relative_path="Renders/Glow_0005.png",
            slug="glow",
            title="Glow (8 frames)",
            original_name="Glow [1-8].png",
            package_format="png",
            total_size_bytes=3200,
            file_count=8,
            technical_metadata_json=json.dumps({
                "discovery_reason": "image_sequence",
                "sequence": {"frame_count": 8, "first_frame": "Glow_0001.png", "last_frame": "Glow_0008.png"},
            }),
            availability_status="available",
        )
        db.add(anchor)
        db.flush()
        db.add(CatalogItem(
            id=anchor.id, library_id=lib_id, asset_id=anchor.id,
            kind="image_sequence", format="png", handler_id="automatic", handler_revision="1",
        ))
        db.add(AssetVersion(
            asset_id=anchor.id, label="PNG Sequence (8 frames)", package_format="png",
            relative_path="Renders/Glow_0005.png", part_paths_json=json.dumps(["Renders/Glow_0005.png"]),
            size_bytes=3200, is_primary=True,
        ))
        db.commit()
        anchor_id = anchor.id

        scan_res = scan_library(db, lib_id, compute_dir_sizes=False)
        assert scan_res["status"] == "completed"
        assert scan_res["pruned"] == 0
        assert any("Preserved legacy image_sequence anchor" in w for w in scan_res["warnings"])

        # Legacy sequence anchor was NOT overwritten by frame 5
        refreshed = db.get(Asset, anchor_id)
        assert refreshed.title == "Glow (8 frames)"
        assert db.get(CatalogItem, anchor_id).kind == "image_sequence"
        frame = db.scalar(select(CatalogOccurrence).where(
            CatalogOccurrence.container_asset_id == anchor_id, CatalogOccurrence.member_key != "",
        ))
        assert frame is not None and frame.item_id != anchor_id
        frame_id = frame.item_id
        sequence_id = db.scalar(select(CatalogGroup.item_id).where(CatalogGroup.library_id == lib_id))
        assert scan_library(db, lib_id)["status"] == "completed"
        assert db.get(CatalogOccurrence, frame.id).item_id == frame_id

    # Phase 1B: Attempting to download the legacy sequence fails closed (422) and hides download links
    assert client.get(f"/api/downloads/assets/{anchor_id}").status_code == 422
    assert client.get(f"/api/assets/{anchor_id}/download-info").status_code == 422
    detail = client.get(f"/api/assets/{anchor_id}").json()
    assert detail["download_url"] is None
    assert detail["download_blocked_reason"]
    assert all(v["download_url"] is None for v in detail["versions"])

    frame_detail = client.get(f"/api/items/{frame_id}").json()
    assert frame_detail["title"] == "Glow_0005.png"
    assert frame_detail["occurrence_id"] == frame_id
    group = client.get(f"/api/items/{sequence_id}").json()
    assert len(group["contents"]["members"]) == 8
    assert group["contents"]["members"][4]["item_id"] == frame_id
    plan = client.post(f"/api/items/{sequence_id}/delivery-plan", json={"scope": "virtual_sequence"})
    assert plan.status_code == 200 and plan.json()["eligible"]
    response = client.post(f"/api/items/{sequence_id}/deliver", json={
        "scope": "virtual_sequence", "selection_revision": plan.json()["selection_revision"],
    })
    assert response.status_code == 200
    with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
        names = [f"Glow_{number:04}.png" for number in range(1, 9)]
        assert archive.namelist() == names
        assert all(archive.read(name) == (renders / name).read_bytes() for name in names)
    with factory() as db:
        db.get(CatalogOccurrence, frame_id).allowed_operations_json = "[]"
        db.commit()
    assert client.get(f"/api/items/{frame_id}").status_code == 404
    visible_members = client.get(f"/api/items/{sequence_id}/members").json()
    assert all(member["item_id"] != frame_id for member in visible_members["items"])
    assert visible_members["total"] == 7
    withdrawn = client.post(f"/api/items/{sequence_id}/delivery-plan", json={"scope": "virtual_sequence"})
    assert withdrawn.status_code == 404

    ctx = client.post("/api/search/context", json={"library_id": lib_id, "query": "Glow", "limit": 10}).json()
    anchor_cand = next((c for c in ctx["candidates"] if c["id"] == anchor_id), None)
    if anchor_cand is not None:
        assert "download" not in anchor_cand["allowed_operations"]
        assert "download_url" not in anchor_cand["actions"]


def test_phase1b_multipart_refusal_and_nested_directory_zip_freshness(app_client, tmp_path: Path):
    client, factory, sample_dir = app_client
    _login(client)

    # 1. Multipart archive on Unreal fixture must refuse part-one delivery (422) while versioned ZIP works (200)
    with factory() as db:
        ue_lib = db.scalar(select(Library).where(Library.library_type == "unreal"))
        assert scan_library(db, ue_lib.id, compute_dir_sizes=False)["status"] == "completed"
        multipart = db.scalar(select(Asset).where(Asset.package_format == "multipart_7z"))
        dragon = db.scalar(select(Asset).where(Asset.title.like("%Dragon IK%")))
        assert multipart is not None and dragon is not None
        multipart_id = multipart.id
        dragon_id = dragon.id
        dragon_ver_id = dragon.versions[0].id

    assert client.get(f"/api/downloads/assets/{multipart_id}").status_code == 422
    assert client.get(f"/api/assets/{multipart_id}/download-info").status_code == 422
    mp_detail = client.get(f"/api/assets/{multipart_id}").json()
    assert mp_detail["download_url"] is None
    assert mp_detail["download_blocked_reason"]
    assert all(v["download_url"] is None for v in mp_detail["versions"])

    # Sound versioned ZIP download still returns 200 with valid ZIP bytes
    dl_dragon = client.get(f"/api/downloads/assets/{dragon_id}?version_id={dragon_ver_id}")
    assert dl_dragon.status_code == 200
    with zipfile.ZipFile(io.BytesIO(dl_dragon.content)) as zf:
        assert any(name.endswith("TestMesh.uasset") for name in zf.namelist())

    # 2. Nested edit inside Blender Scene directory bypasses stale cache and delivers exact new bytes
    root = tmp_path / "BlenderScene"
    scene_dir = root / "Scene"
    scene_dir.mkdir(parents=True)
    (scene_dir / "chair.blend").write_bytes(b"BLENDER-v305" + b"\x00" * 32)
    tex_path = scene_dir / "textures" / "wood.png"
    _write_png(tex_path, color=(120, 70, 30))
    orig_tex_bytes = tex_path.read_bytes()

    lib_id = client.post("/api/libraries", json={"name": "BlenderScene", "root_path": str(root), "library_type": "automatic"}).json()["id"]
    with factory() as db:
        assert scan_library(db, lib_id, compute_dir_sizes=False)["status"] == "completed"
        scene_asset = db.scalar(select(Asset).where(Asset.library_id == lib_id, Asset.relative_path == "Scene"))
        assert scene_asset is not None
        scene_id = scene_asset.id

    dl1 = client.get(f"/api/downloads/assets/{scene_id}")
    assert dl1.status_code == 200
    assert dl1.headers.get("X-Depot-Delivery-Mode") == "zip_cache"
    with zipfile.ZipFile(io.BytesIO(dl1.content)) as zf:
        assert zf.read("Scene/textures/wood.png") == orig_tex_bytes

    # Overwrite nested texture (even without parent dir mtime changing) and rescan with default options
    _write_png(tex_path, color=(20, 200, 60))
    new_tex_bytes = tex_path.read_bytes()
    assert new_tex_bytes != orig_tex_bytes
    with factory() as db:
        assert scan_library(db, lib_id, force=False, compute_dir_sizes=False)["status"] == "completed"

    dl2 = client.get(f"/api/downloads/assets/{scene_id}")
    assert dl2.status_code == 200
    with zipfile.ZipFile(io.BytesIO(dl2.content)) as zf:
        assert zf.read("Scene/textures/wood.png") == new_tex_bytes


def test_phase1c_zero_outbound_calls_when_disabled_and_approved_category_survives_reindex(app_client, tmp_path: Path):
    client, factory, _ = app_client
    _login(client)

    # 1. Verify zero outbound provider calls even when links exist and mock transport is injected
    outbound_urls: list[str] = []

    def _fail_transport(request: httpx.Request) -> httpx.Response:
        outbound_urls.append(str(request.url))
        return httpx.Response(200, json={})

    with factory() as db:
        ue_lib = db.scalar(select(Library).where(Library.library_type == "unreal"))
        scan_library(db, ue_lib.id, compute_dir_sizes=False)
        dragon = db.scalar(select(Asset).where(Asset.title.like("%Dragon IK%")))
        vig = db.scalar(select(Asset).where(Asset.original_name == "CL_West_AA_Avenger_v2.0.1.zip"))
        assert dragon is not None and vig is not None

        # Ensure remote-only preview does NOT redirect to remote URL
        remote_prev = AssetPreview(
            asset_id=dragon.id, media_type="video", origin="marketplace",
            remote_url="https://cdn.example.invalid/video.mp4", mime_type="video/mp4",
        )
        db.add(remote_prev)
        db.commit()
        remote_prev_id = remote_prev.id

        with httpx.Client(transport=httpx.MockTransport(_fail_transport)) as mock_client:
            r1 = enrich_asset_sync(db, dragon.id, client=mock_client, allow_fab_search_fallback=True, rate_limit_sec=0.0)
            r2 = enrich_vigilante_from_wikipedia(db, vig, mock_client, min_interval=0.0)
        assert r1["external_blocked"] is True
        assert r2["external_blocked"] is True
        assert outbound_urls == []

    # Remote preview must return 404 (never 307 redirect!)
    prev_resp = client.get(f"/api/media/thumbnails/{remote_prev_id}", follow_redirects=False)
    assert prev_resp.status_code == 404

    # 2. Absent AI library policy defaults to denied -> zero inference calls!
    ai_calls: list[str] = []

    def _ai_handler(request: httpx.Request) -> httpx.Response:
        ai_calls.append(str(request.url))
        return httpx.Response(200, json={"response": json.dumps({
            "short_description": "Verified AI description",
            "candidate_category": "audio",
            "confidence": 0.9,
        })})

    set_inference_transport_for_tests(lambda: httpx.MockTransport(_ai_handler))
    try:
        root = tmp_path / "AiOptIn"
        _write_png(root / "Icon.png", color=(50, 90, 210))
        lib_id = client.post("/api/libraries", json={"name": "AiOptIn", "root_path": str(root), "library_type": "automatic"}).json()["id"]
        with factory() as db:
            scan_library(db, lib_id, compute_dir_sizes=False)
            icon_id = db.scalar(select(Asset.id).where(Asset.library_id == lib_id))

        host = client.post("/api/ai/hosts", json={
            "name": "Stub", "provider": "ollama", "endpoint_url": "http://127.0.0.1:11434",
            "enabled_operations": ["vision"], "models": {"vision": "llava"},
        }).json()

        # Absent policy -> denied by default -> 0 enqueued, 0 calls
        pol = client.get(f"/api/ai/libraries/{lib_id}/policy").json()
        assert pol["allow_inference"] is False
        with factory() as db:
            enq_denied = enqueue_inference_for_library(db, lib_id, host_id=host["id"])
            assert enq_denied["enqueued"] == 0
            assert ai_calls == []

        # Explicitly opt in -> run vision -> approve category & description -> must survive unchanged rescan AND reindex!
        assert client.patch(f"/api/ai/libraries/{lib_id}/policy", json={"allow_inference": True}).status_code == 200
        with factory() as db:
            assert enqueue_inference_for_library(db, lib_id, host_id=host["id"])["enqueued"] == 0
        assert client.put(f"/api/ai/assets/{icon_id}/analysis-permission", json={"allow": True}).status_code == 200
        with factory() as db:
            enq_ok = enqueue_inference_for_library(db, lib_id, host_id=host["id"])
            assert enq_ok["enqueued"] == 1
            disp = dispatch_host_jobs(db, host["id"], manual=True)
            assert disp["completed"] == 1

        sugs = client.get("/api/ai/suggestions").json()["items"]
        cat_sug = next(s for s in sugs if s["field_name"] == "category_slug")
        desc_sug = next(s for s in sugs if s["field_name"] == "description")
        assert client.post(f"/api/ai/suggestions/{cat_sug['id']}/review", json={"decision": "approved"}).status_code == 200
        assert client.post(f"/api/ai/suggestions/{desc_sug['id']}/review", json={"decision": "approved"}).status_code == 200

        with factory() as db:
            asset = db.get(Asset, icon_id)
            overrides = set(json.loads(asset.manual_override_fields_json or "[]"))
            assert "category_id" in overrides and "description" in overrides
            assert asset.category.slug == "audio"
            assert asset.description == "Verified AI description"

            # Unchanged rescan + single-item reindex MUST preserve approved category and description
            assert scan_library(db, lib_id, force=False, compute_dir_sizes=False)["status"] == "completed"
            assert reindex_single_asset(db, icon_id)["status"] == "completed"
            db.refresh(asset)
            assert asset.category.slug == "audio"
            assert asset.description == "Verified AI description"
    finally:
        set_inference_transport_for_tests(None)
