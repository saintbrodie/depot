"""Initial M5 coverage for independent sources in a disorganized synthetic share."""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from zipfile import ZipFile

import pytest
from PIL import Image
from sqlalchemy import select

from app.models import Asset, Library, User
from app.models.catalog import CatalogLibraryGrant, CatalogLibraryPolicy
from app.services.creative_formats import classify_file
from app.services.indexer import reindex_single_asset, scan_library
from test_scan_coverage import _directory_link


def _snapshot(root: Path):
    return {
        path.relative_to(root).as_posix(): (path.read_bytes(), path.stat().st_mtime_ns)
        for path in root.rglob("*") if path.is_file()
    }


def _login(client, username="admin"):
    passwords = {"admin": "test-admin-pass-123", "artist": "artist-pass-123"}
    assert client.post("/api/auth/login", json={"username": username, "password": passwords[username]}).status_code == 200


def _create(client, root, **options):
    response = client.post("/api/libraries", json={
        "name": root.name, "root_path": str(root), "library_type": "automatic", "discovery_config": options,
    })
    assert response.status_code == 201, response.text
    return response.json()["id"]


def test_automatic_inventory_keeps_files_generic_or_corroborated_and_sources_unchanged(app_client, tmp_path):
    client, factory, _ = app_client
    root = tmp_path / "Disorganized fixtures"
    loose = {
        "Archive/Brand Guidelines.jpg": b"%PDF-1.7\nfixture header",
        "Graphics/Client Logo.svg": b'<svg xmlns="http://www.w3.org/2000/svg"/>',
        "Branding/Working.psd": b"8BPS\0\1" + b"fixture",
        "Branding/Large.psb": b"8BPS\0\2" + b"fixture",
        "Templates/Template.potx": b"catalog placeholder",
        "Templates/Motion.mogrt": b"catalog placeholder",
        "Textures/Oak Normal.dds": b"DDS " + b"fixture",
        "Maps/Furniture.blend": b"BLENDER" + b"fixture",
        "Random/Poster.svg": b'<svg xmlns="http://www.w3.org/2000/svg"/>',
        "Random/Unknown.fixture": b"unknown file",
        "Video/Clip.mxf": b"corrupt catalog fixture",
        "Video/Room Tone.wav": b"RIFF\0\0\0\0WAVE",
        "Software/Fixture.msi": b"inert software placeholder",
        "Temp/Private/Must Not Appear.txt": b"excluded",
        "Random/.DS_Store": b"not catalog content",
        "Random/Workflow.json": json.dumps({"nodes": [{"id": 1, "type": "Fixture"}], "links": []}).encode(),
        "Random/Client Notes.json": b'{"notes":"fixture"}',
        "Random/Fonts/Example.otf": b"OTTO" + b"fixture",
        "Random/Projects/Synthetic/Synthetic.uproject": b'{"FileVersion":3,"EngineAssociation":"5.4"}',
        "Random/Projects/Synthetic/Content/Map.umap": b"fixture",
        "Random/Projects/Unrelated.wav": b"RIFF\0\0\0\0WAVE",
    }
    for name, content in loose.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
    for name in ("Graphics/Logo.png", "Branding/Logo.png"):
        with Image.new("RGB", (30, 20), "steelblue") as image:
            image.save(root / name)
    with ZipFile(root / "Archive" / "Generic Unreal 5.4.zip", "w") as archive:
        archive.writestr("ordinary/Reference.txt", b"unrelated")
    with ZipFile(root / "Archive" / "Confirmed.zip", "w") as archive:
        archive.writestr("Toy/Toy.uproject", b'{"FileVersion":3,"EngineAssociation":"5.4"}')
        archive.writestr("Toy/Content/Toy.uasset", b"known fixture")
    original = _snapshot(root)
    _login(client)
    library_id = _create(client, root, exclude_paths=["Temp/Private"])
    dry_url = f"/api/libraries/{library_id}/dry-run"
    dry = client.post(dry_url, json={})
    assert dry.status_code == 200, dry.text
    report = dry.json()
    expected = {name for name in original if not name.startswith("Random/Projects/Synthetic/")} - {
        "Software/Fixture.msi", "Temp/Private/Must Not Appear.txt", "Random/.DS_Store",
    }
    expected.add("Random/Projects/Synthetic")
    samples = {asset["relative_path"]: asset for asset in report["sample_assets"]}
    assert set(samples) == expected
    assert samples["Archive/Generic Unreal 5.4.zip"]["kind"] == "archive"
    assert samples["Archive/Generic Unreal 5.4.zip"]["ue_versions"] == []
    assert samples["Archive/Confirmed.zip"]["reason"] == "unreal_archive_structure"
    assert samples["Archive/Brand Guidelines.jpg"]["package_format"] == "pdf"
    assert samples["Archive/Brand Guidelines.jpg"]["reason"] == "signature_overrides_extension"
    assert samples["Random/Workflow.json"]["kind"] == "workflow"
    assert samples["Random/Client Notes.json"]["kind"] == "data"
    assert samples["Random/Unknown.fixture"]["kind"] == "unknown"
    assert samples["Video/Clip.mxf"]["reason"] == "extension_only"
    assert {entry["relative_path"] for entry in report["coverage"]["exclusions"]} >= {
        "Software/Fixture.msi", "Random/.DS_Store", "Temp/Private",
    }
    with factory() as db:
        assert db.scalars(select(Asset).where(Asset.library_id == library_id)).all() == []
        assert db.scalar(select(Library).where(Library.library_type == "unreal")).last_scan_at is None
        assert scan_library(db, library_id, compute_dir_sizes=False)["status"] == "completed"
        ids = {asset.relative_path: asset.id for asset in db.scalars(select(Asset).where(Asset.library_id == library_id))}
        assert set(ids) == expected
        assert ids["Graphics/Logo.png"] != ids["Branding/Logo.png"]
        assert scan_library(db, library_id, compute_dir_sizes=False)["status"] == "completed"
        assert {asset.relative_path: asset.id for asset in db.scalars(
            select(Asset).where(Asset.library_id == library_id),
        )} == ids
        assert reindex_single_asset(db, ids["Archive/Generic Unreal 5.4.zip"])["status"] == "completed"

    matching = client.get("/api/assets", params={
        "library_id": library_id, "application": "adobe-illustrator", "kind": "vector", "folder": "Graphics",
    }).json()
    assert [asset["id"] for asset in matching["items"]] == [ids["Graphics/Client Logo.svg"]]
    assert {"value": "adobe-illustrator", "count": 2} in matching["facets"]["applications"]
    unknown_id = ids["Random/Unknown.fixture"]
    detail = client.get(f"/api/assets/{unknown_id}").json()
    assert detail["capabilities"]["preview"] == "unsupported"
    assert client.get(detail["download_url"]).content == original["Random/Unknown.fixture"][0]
    assert client.get("/api/assets", params={"q": "Must Not Appear"}).json()["total"] == 0
    assert client.get("/api/assets", params={"library_id": library_id, "q": "Branding"}).json()["total"] == 3
    patched = client.patch(f"/api/assets/{unknown_id}", json={"category_slug": "textures"})
    assert patched.status_code == 200
    with factory() as db:
        assert scan_library(db, library_id, force=True)["status"] == "completed"
        assert db.get(Asset, unknown_id).category.slug == "textures"
        artist = db.scalar(select(User).where(User.username == "artist"))
        db.add(CatalogLibraryPolicy(library_id=library_id, revision="protected"))
        db.add(CatalogLibraryGrant(library_id=library_id, user_id=artist.id, operation="preview"))
        db.commit()
    _login(client, "artist")
    hidden = client.get("/api/assets", params={"library_id": library_id}).json()
    assert hidden["items"] == [] and hidden["total"] == 0
    assert all(entry["value"] != "adobe-illustrator" for entry in hidden["facets"]["applications"])
    assert client.get(f"/api/downloads/assets/{unknown_id}").status_code == 404
    assert _snapshot(root) == original


def test_automatic_relocation_uses_same_inventory_and_excludes_linked_sibling(app_client, tmp_path):
    client, factory, _ = app_client
    _login(client)
    old_root = tmp_path / "Automatic original"
    new_root = tmp_path / "Automatic relocated"
    sibling = tmp_path / "Outside fixture"
    sibling.mkdir()
    (sibling / "Private.mp4").write_bytes(b"outside authorized root")
    (old_root / "Branding").mkdir(parents=True)
    (old_root / "Branding" / "Brief.pdf").write_bytes(b"%PDF-1.7 generated")
    shutil.copytree(old_root, new_root)
    _directory_link(old_root / "Redirect", sibling)
    _directory_link(new_root / "Redirect", sibling)
    connection = _create(client, old_root)
    with factory() as db:
        scan = scan_library(db, connection)
        assert scan["status"] == "completed" and scan["discovered"] == 1
        assert {"relative_path": "Redirect", "reason": "linked_or_unsafe_source"} in scan["coverage"]["exclusions"]
        asset_id = db.scalar(select(Asset.id).where(Asset.library_id == connection))
    body = {"new_root_path": str(new_root)}
    preview = client.post(f"/api/libraries/{connection}/relocate/preview", json=body)
    assert preview.status_code == 200, preview.text
    assert preview.json()["matched_count"] == 1 and preview.json()["new_count"] == 0
    relocated = client.post(f"/api/libraries/{connection}/relocate/apply", json=body)
    assert relocated.status_code == 200, relocated.text
    assert client.get(f"/api/downloads/assets/{asset_id}").content == b"%PDF-1.7 generated"
    assert (sibling / "Private.mp4").read_bytes() == b"outside authorized root"


def test_automatic_software_inventory_is_explicit_and_legacy_conversion_is_guarded(app_client, tmp_path):
    client, factory, _ = app_client
    _login(client)
    root = tmp_path / "Inert software fixtures"
    root.mkdir()
    (root / "Fixture.dll").write_bytes(b"not executable")
    allowed = _create(client, root, allow_software=True)
    with factory() as db:
        assert scan_library(db, allowed)["status"] == "completed"
        asset = db.scalar(select(Asset).where(Asset.library_id == allowed))
        legacy = db.scalar(select(Library).where(Library.library_type == "unreal"))
        legacy_id = legacy.id
        assert asset.original_name == "Fixture.dll"
    assert client.get(f"/api/assets/{asset.id}").json()["catalog_kind"] == "software"
    assert client.patch(f"/api/libraries/{legacy_id}", json={"library_type": "automatic"}).status_code == 409
    assert client.patch(f"/api/libraries/{allowed}", json={"discovery_config": {"allow_software": False}}).status_code == 409
    assert client.post("/api/libraries", json={
        "name": "Invalid exclusion", "root_path": str(root), "library_type": "automatic",
        "discovery_config": {"exclude_paths": ["../adjacent"]},
    }).status_code == 422


@pytest.mark.parametrize(("name", "kind", "app"), [
    ("set.unity", "unity_project", "unity"),
    ("shot.aep", "motion_project", "adobe-after-effects"),
    ("sequence.prproj", "video_project", "adobe-premiere-pro"),
    ("paint.spp", "material_project", "substance-3d-painter"),
    ("edit.drp", "video_project", "davinci-resolve"),
    ("capture.dng", "camera_original", None),
    ("look.cube", "lut", None),
    ("brush.abr", "preset", "adobe-photoshop"),
])
def test_creative_extension_hints_are_tentative_and_require_no_decoder(name, kind, app):
    result = classify_file(name, b"placeholder")
    assert result.kind == kind and result.confidence == "tentative"
    if app:
        assert app in result.applications
