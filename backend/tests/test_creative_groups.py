"""Generated Creative Library grouping fixtures."""

from io import BytesIO
from pathlib import Path
from zipfile import ZipFile

import pytest
from PIL import Image
from sqlalchemy import select

from app.models import Asset
from app.models.catalog import CatalogGroup, CatalogItem, CatalogMembership, CatalogOccurrence, CatalogProductChild
from app.services.catalog import add_product_child
from app.services.handler_contracts import ResourceLimits
from app.services.indexer import scan_library
from creative_fixtures import blank_font
from test_automatic_catalog import _create, _login, _snapshot


def _write(root: Path, relative: str, payload: bytes) -> None:
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(payload)


def _png(root: Path, relative: str, size: int) -> None:
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    with Image.new("RGB", (size, size), (16, 140, 62)) as image:
        image.save(path)


def _group_fixture(root):
    svg = b'<svg xmlns="http://www.w3.org/2000/svg" width="12" height="12"><rect width="4" height="5"/></svg>'
    _write(root, "Graphics/Kit A/SVG/Beacon.svg", svg)
    _write(root, "Graphics/Kit A/EPS/Beacon.eps", b"%!PS-Adobe-3.0 EPSF-3.0")
    _write(root, "Graphics/Kit A/PSD/Beacon.psd", b"8BPS\0\x01" + bytes(28))
    _write(root, "Graphics/Kit A/Icons.iconjar/icons/Beacon.svg", svg)
    _write(root, "Graphics/Kit B/SVG/Beacon.svg", svg + b"\n")
    for size in (256, 512):
        _png(root, f"Graphics/Kit A/PNG/{size}x{size}/Beacon.png", size)


def _groups(factory, library_id):
    with factory() as db:
        return {(g.group_kind, g.boundary_key): g.item_id for g in db.scalars(
            select(CatalogGroup).where(CatalogGroup.library_id == library_id)
        )}


def test_variant_kit_keeps_physical_members_and_reviews_exact_copy(app_client, tmp_path):
    client, factory, _ = app_client
    root = tmp_path / "Assets"
    _group_fixture(root)
    original = _snapshot(root)
    _login(client)
    library_id = _create(client, root)
    with factory() as db:
        scan_library(db, library_id, compute_dir_sizes=False)
    groups = _groups(factory, library_id)
    variant = groups["variant", "Graphics/Kit A/beacon"]
    kit = groups["variant_kit", "Graphics/Kit A"]
    with factory() as db:
        assert db.get(CatalogItem, variant).asset_id is None
        assert db.get(CatalogProductChild, (kit, variant)).state == "active"
        assert db.scalar(select(CatalogItem.id).join(Asset, Asset.id == CatalogItem.asset_id).where(
            Asset.library_id == library_id, Asset.relative_path == "Graphics/Kit B/SVG/Beacon.svg",
        ))
        copy_id = db.scalar(select(Asset.id).where(Asset.library_id == library_id,
            Asset.relative_path == "Graphics/Kit A/Icons.iconjar/icons/Beacon.svg"))
        assert db.get(CatalogMembership, (variant, copy_id, "alternate")).state == "suggested"
    detail = client.get(f"/api/items/{variant}").json()
    assert detail["contents"]["total_authorized_members"] == 5
    review = client.post(f"/api/items/{variant}/decisions", json={"action": "keep_together"})
    assert review.is_success
    assert client.get(f"/api/items/{variant}").json()["contents"]["total_authorized_members"] == 6
    with factory() as db:
        db.get(CatalogOccurrence, copy_id).allowed_operations_json = '["preview"]'
        db.commit()
    assert client.get(f"/api/items/{variant}").json()["contents"]["total_authorized_members"] == 5
    assert _snapshot(root) == original
    projected = client.get("/api/assets", params={"library_id": library_id, "q": "Beacon", "result_mode": "packs"}).json()
    assert variant in {item["id"] for item in projected["items"]}
    files = client.get("/api/assets", params={"library_id": library_id, "q": "Beacon.png", "result_mode": "files"}).json()
    assert variant not in {item["id"] for item in files["items"]}


def test_variant_membership_and_human_decisions_survive_rescans(app_client, tmp_path):
    client, factory, _ = app_client
    root = tmp_path / "Assets"
    _group_fixture(root)
    _login(client)
    library_id = _create(client, root)
    with factory() as db:
        scan_library(db, library_id, compute_dir_sizes=False)
        ids = dict(db.execute(select(Asset.relative_path, Asset.id).where(Asset.library_id == library_id)).all())
    locator = ("variant", "Graphics/Kit A/beacon")
    group_id = _groups(factory, library_id)[locator]
    decision = client.post(f"/api/items/{group_id}/decisions", json={"action": "show_separately"}).json()
    (root / "Graphics/Kit A/PNG/256x256/Beacon.png").unlink()
    _png(root, "Graphics/Kit A/PNG/1024x1024/Beacon.png", 1024)
    _write(root, "Other/Fixture.txt", b"synthetic")
    with factory() as db:
        scan_library(db, library_id, compute_dir_sizes=False)
        assert db.get(Asset, ids["Graphics/Kit A/PNG/512x512/Beacon.png"]).availability_status == "available"
    assert _groups(factory, library_id)[locator] == group_id
    detail = client.get(f"/api/items/{group_id}").json()
    assert detail["grouping"]["decision_id"] == decision["decision_id"]
    assert detail["contents"]["total_authorized_members"] == 0
    undo = client.post(f"/api/items/{group_id}/decisions/{decision['decision_id']}/undo")
    assert undo.is_success
    assert client.get(f"/api/items/{group_id}").json()["contents"]["total_authorized_members"] == 5


def test_motion_group_keeps_two_leads_and_reconciles_only_complete_dependency_coverage(app_client, tmp_path):
    client, factory, _ = app_client
    root = tmp_path / "Assets"
    for name in ("Glitch", "Glitch 4K"):
        _write(root, f"Motion/{name}.prproj", b'<PremiereData Version="3"><Project Version="1" ObjectID="1"/></PremiereData>')
    _write(root, "Motion/(Files)/noise.wav", b"RIFF\0\0\0\0WAVE")
    _write(root, "Motion/unrelated.wav", b"RIFF\0\0\0\0WAVE")
    _write(root, "Motion/Guide.pdf", b"%PDF-1.7\n%%EOF")
    _png(root, "Motion/Demo.png", 16)
    _login(client)
    library_id = _create(client, root)
    with factory() as db:
        scan_library(db, library_id, compute_dir_sizes=False)
    group_id = _groups(factory, library_id)["product_pack", "Motion"]
    detail_url = f"/api/items/{group_id}"
    detail = client.get(detail_url).json()
    assert sum(member["role"] == "lead" for member in detail["contents"]["members"]) == 2
    assert {member["role"] for member in detail["contents"]["members"]} >= {"dependency", "documentation", "cover"}
    assert "unrelated" not in {member["title"] for member in detail["contents"]["members"]}
    assert detail["compatibility"]["dependency_status"] == "unknown"
    (root / "Motion/(Files)/noise.wav").unlink()
    with factory() as db:
        scan_library(db, library_id, compute_dir_sizes=False, limits=ResourceLimits(max_entries=1))
    assert client.get(detail_url).json()["compatibility"]["dependency_status"] == "unknown"
    with factory() as db:
        scan_library(db, library_id, compute_dir_sizes=False)
    assert client.get(detail_url).json()["compatibility"]["dependency_status"] == "incomplete"


def test_font_material_nested_and_sequence_groups_do_not_consume_loose_files(app_client, tmp_path):
    client, factory, _ = app_client
    root = tmp_path / "Assets"
    _group_fixture(root)
    for style in ("Regular", "Bold"):
        _write(root, f"Typography/Oak {style}.ttf", blank_font())
    for role in ("Albedo", "Normal", "Roughness"):
        _png(root, f"Textures/Oak_{role}.png", 16)
    for idx in range(8):
        _png(root, f"Frames/Bloom.{idx:04d}.png", 12)
        _png(root, f"Photos/IMG_{idx:04d}.png", 12)
    original = _snapshot(root)
    _login(client)
    library_id = _create(client, root)
    with factory() as db:
        scan_library(db, library_id, compute_dir_sizes=False)
    groups = _groups(factory, library_id)
    assert ("font_family", "Typography/oak") in groups and ("material_set", "Textures/oak") in groups
    assert sum(kind == "sequence" for kind, _ in groups) == 1
    with factory() as db, pytest.raises(ValueError, match="cycle"):
        add_product_child(db, groups["variant", "Graphics/Kit A/beacon"], groups["variant_kit", "Graphics/Kit A"])
    assert _snapshot(root) == original


def test_group_review_and_exact_selected_delivery(app_client, tmp_path):
    client, factory, _ = app_client
    root = tmp_path / "Assets"
    _group_fixture(root)
    _write(root, "Graphics/Kit B/EPS/Beacon.eps", b"%!PS generated")
    _login(client)
    library_id = _create(client, root)
    with factory() as db:
        scan_library(db, library_id, compute_dir_sizes=False)
    groups = _groups(factory, library_id)
    source = groups["variant", "Graphics/Kit A/beacon"]
    destination = groups["variant", "Graphics/Kit B/beacon"]
    url = f"/api/items/{source}"
    original = _snapshot(root)
    detail = client.get(url).json()
    raster = [row for row in detail["contents"]["members"] if row["role"] == "raster"]
    assert {(row["width"], row["height"]) for row in raster} == {(256, 256), (512, 512)}
    cover = client.put(url + "/group-cover", json={"occurrence_id": raster[0]["occurrence_id"]})
    assert cover.is_success and client.get(url).json()["gallery"]
    select_files = {"scope": "approved_subset", "selected_member_ids": [row["occurrence_id"] for row in raster]}
    plan = client.post(url + "/delivery-plan", json=select_files).json()
    assert plan["eligible"] and plan["member_count"] == 2
    download = client.post(url + "/deliver", json={**select_files, "selection_revision": plan["selection_revision"]})
    with ZipFile(BytesIO(download.content)) as archive:
        assert {name: archive.read(name) for name in archive.namelist()} == {
            f"PNG/{n}x{n}/Beacon.png": (root / f"Graphics/Kit A/PNG/{n}x{n}/Beacon.png").read_bytes()
            for n in (256, 512)
        }
    move = client.post(url + "/member-moves", json={"occurrence_id": raster[0]["occurrence_id"], "target_item_id": destination})
    assert move.is_success, move.text
    with factory() as db:
        scan_library(db, library_id, compute_dir_sizes=False)
    assert client.get(url).json()["contents"]["total_authorized_members"] == 4
    assert client.get(f"/api/items/{destination}").json()["contents"]["total_authorized_members"] == 3
    assert client.post(url + "/deliver", json={**select_files, "selection_revision": plan["selection_revision"]}).status_code >= 400
    assert client.post(url + f"/member-moves/{move.json()['decision_id']}/undo").is_success
    assert client.get(url).json()["contents"]["total_authorized_members"] == 5
    assert _snapshot(root) == original
