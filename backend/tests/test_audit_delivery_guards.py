"""Audit regressions using only synthetic source libraries and disposable catalogs."""

import io
import zipfile
from pathlib import Path

import pytest
from PIL import Image
from sqlalchemy import select

from app.models import Asset, Library, User
from app.models.catalog import CatalogOccurrence
from app.services.folder_delivery import BundleError
from app.services.indexer import scan_library
from app.services.zip_exports import plan_zip_export


def scan_fixture(factory, root, mode="automatic", library_id=None):
    with factory() as db:
        if library_id is None:
            lib = Library(name=root.name, root_path=str(root), library_type=mode)
            db.add(lib)
            db.commit()
            library_id = lib.id
        result = scan_library(db, library_id, compute_dir_sizes=False)
        assert result["status"] == "completed"
        return library_id, dict(db.execute(
            select(Asset.relative_path, Asset.id).where(Asset.library_id == library_id)
        ).all())


def login(client, artist=False):
    username = "artist" if artist else "admin"
    password = "artist-pass-123" if artist else "test-admin-pass-123"
    assert client.post("/api/auth/login", json={"username": username, "password": password}).status_code == 200


def zip_entries(response):
    assert response.status_code == 200, response.text
    with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
        return {name: archive.read(name) for name in archive.namelist()}


def test_f1_zip_member_rules_match_legacy_export_and_recheck_revocation(app_client, tmp_path):
    client, factory, _ = app_client
    root = tmp_path / "Models"
    root.mkdir()
    with zipfile.ZipFile(root / "Meshes.zip", "w") as archive:
        archive.writestr("first.fbx", b"first")
        archive.writestr("second.fbx", b"second")
    _, ids = scan_fixture(factory, root)
    asset_id = ids["Meshes.zip"]
    route = f"/api/items/{asset_id}"
    login(client, artist=True)

    with factory() as db:
        container = db.get(CatalogOccurrence, asset_id)
        container.license_status = "known"
        container.allowed_operations_json = '["search","preview","download","export"]'
        members = {
            m.member_key: m for m in db.scalars(select(CatalogOccurrence).where(
                CatalogOccurrence.container_asset_id == asset_id, CatalogOccurrence.member_key != "",
            ))
        }
        first, second = members["first.fbx"], members["second.fbx"]
        first.license_status = second.license_status = "known"
        first.allowed_operations_json = '["search","download","export"]'
        second.allowed_operations_json = '["search"]'
        first_id, second_id = first.id, second.id
        db.commit()
        artist_id = db.scalar(select(User.id).where(User.username == "artist"))
        assert plan_zip_export(db, asset_id, artist_id, None, frozenset({first_id}), downloading=True).selected_ids == {first_id}
        for denied in ({second_id}, {first_id, second_id}):
            with pytest.raises(BundleError):
                plan_zip_export(db, asset_id, artist_id, None, frozenset(denied), downloading=True)
            denied_selection = {"scope": "zip_members", "selected_member_ids": list(denied)}
            assert client.post(f"{route}/delivery-plan", json=denied_selection).status_code == 404

    allowed = {"scope": "zip_members", "selected_member_ids": [first_id]}
    plan = client.post(f"{route}/delivery-plan", json=allowed)
    assert plan.status_code == 200
    allowed["selection_revision"] = plan.json()["selection_revision"]
    assert zip_entries(client.post(f"{route}/deliver", json=allowed)) == {"first.fbx": b"first"}
    with factory() as db:
        db.get(CatalogOccurrence, first_id).allowed_operations_json = '["search"]'
        db.commit()
    assert client.post(f"{route}/deliver", json=allowed).status_code == 404


@pytest.mark.parametrize("mode", ["automatic", "unreal"])
def test_f2_multipart_requires_contiguous_parts_and_preserves_last_set(app_client, tmp_path, mode):
    client, factory, _ = app_client
    root = tmp_path / "Archive"
    root.mkdir()
    names = [f"Harbour_UE_5.4.7z.{n:03}" for n in range(1, 4)]
    (root / names[0]).write_bytes(b"first")
    (root / names[2]).write_bytes(b"third")
    lib, ids = scan_fixture(factory, root, mode)
    login(client)
    asset_id = ids[names[0]]
    route = f"/api/items/{asset_id}"
    scope = {"scope": "multipart_set"}
    plan = client.post(f"{route}/delivery-plan", json=scope)
    assert plan.status_code == 200
    assert not plan.json()["eligible"]
    assert client.get(f"/api/downloads/assets/{asset_id}").status_code != 200

    (root / names[1]).write_bytes(b"second")
    _, ids = scan_fixture(factory, root, mode, lib)
    route = f"/api/items/{ids[names[0]]}"
    plan = client.post(f"{route}/delivery-plan", json=scope).json()
    assert plan["eligible"]
    assert plan["release_label"].startswith("Observed multipart")
    bound = {**scope, "selection_revision": plan["selection_revision"]}
    assert zip_entries(client.post(f"{route}/deliver", json=bound)) == {
        names[0]: b"first", names[1]: b"second", names[2]: b"third",
    }
    (root / names[2]).unlink()
    scan_fixture(factory, root, mode, lib)
    assert not client.post(f"{route}/delivery-plan", json=scope).json()["eligible"]


def test_f3_delivery_refuses_implicit_expansion_on_both_routes(app_client, tmp_path):
    client, factory, _ = app_client
    root = tmp_path / "Design"
    pack = root / "Furniture"
    (pack / "textures").mkdir(parents=True)
    (pack / "Chair.blend").write_bytes(b"BLENDER-v305")
    Image.new("RGB", (32, 32), "blue").save(pack / "textures" / "cover.png")
    lib, ids = scan_fixture(factory, root)
    login(client)
    asset_id, child_id = ids["Furniture"], ids["Furniture/Chair.blend"]
    route = f"/api/items/{asset_id}"
    old_route = f"/api/downloads/assets/{asset_id}"
    scope = {"scope": "directory_release"}
    assert client.post(f"{route}/deliver", json={"scope": "direct_file"}).status_code == 422
    assert client.post(f"{route}/deliver", json={**scope, "occurrence_id": child_id}).status_code == 422
    assert client.post(f"{route}/deliver", json={**scope, "selected_member_ids": [child_id]}).status_code == 422
    assert client.post(f"{route}/deliver", json=scope).status_code == 422
    plan = client.post(f"{route}/delivery-plan", json=scope).json()
    bound = {**scope, "selection_revision": plan["selection_revision"]}
    assert zip_entries(client.post(f"{route}/deliver", json=bound)) == zip_entries(client.get(old_route))
    (pack / "node_modules").mkdir()
    (pack / "node_modules" / "ignored.txt").write_text("synthetic")
    scan_fixture(factory, root, library_id=lib)
    assert client.get(old_route).status_code == 409
    assert client.post(f"{route}/deliver", json=bound).status_code == 409


def test_f4_replaced_cover_refreshes_and_denied_input_is_hidden_everywhere(app_client, tmp_path):
    client, factory, _ = app_client
    root = tmp_path / "Covers"
    pack = root / "Furniture"
    (pack / "textures").mkdir(parents=True)
    (pack / "Chair.blend").write_bytes(b"BLENDER-v305")
    cover = pack / "textures" / "cover.png"
    Image.new("RGB", (32, 32), "blue").save(cover)
    lib, ids = scan_fixture(factory, root)
    asset_id = ids["Furniture"]
    login(client, artist=True)
    details = f"/api/items/{asset_id}"
    url = client.get(details).json()["gallery"][0]["url"]
    before = client.get(url)
    assert before.status_code == 200
    Image.new("RGB", (32, 32), "red").save(cover)
    scan_fixture(factory, root, library_id=lib)
    after = client.get(url)
    assert after.status_code == 200 and after.content != before.content
    with factory() as db:
        db.get(CatalogOccurrence, ids["Furniture/textures/cover.png"]).allowed_operations_json = '["search"]'
        db.commit()
    assert client.get(url, headers={"If-None-Match": after.headers["etag"]}).status_code == 404
    assert client.get(details).json()["gallery"] == []
    assert client.get(f"/api/assets/{asset_id}/previews").json()["previews"] == []
    assert client.get(f"/api/assets/{asset_id}").json()["primary_preview_url"] is None
