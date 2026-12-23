"""M4.1 ordinary folder selection and M4.4 download scope."""

from __future__ import annotations

import io
import json
from uuid import uuid4
from zipfile import ZipFile

import pytest
from PIL import Image
from sqlalchemy import select

from app.api import downloads
from app.core.security import create_api_token
from app.models import Asset, User
from app.models.catalog import CatalogOccurrence, CatalogRelationship
from app.services.catalog import sync_physical_item
from app.services.indexer import scan_library
from app.services.search import sync_asset_fts


@pytest.fixture
def material_folder(app_client, tmp_path):
    client, factory, _ = app_client
    assert client.post("/api/auth/login", json={
        "username": "admin", "password": "test-admin-pass-123",
    }).status_code == 200
    root = tmp_path / "Mixed fixtures"
    folder = root / "Random" / "Material set"
    (folder / "maps").mkdir(parents=True)
    for name in ("maps/OakAlbedo.png", "maps/OakNormal.png", "cover.png", "OakCandidate.png"):
        with Image.new("RGB", (32, 32), "brown") as image:
            image.save(folder / name)
    (folder / "attribution.txt").write_bytes(b"Depot synthetic fixture attribution\n")
    (folder / "unrelated.mov").write_bytes(b"unrelated clip")
    response = client.post("/api/libraries", json={
        "name": root.name, "library_type": "mixed", "root_path": str(root),
    })
    assert response.status_code == 201
    library_id = response.json()["id"]
    relative = folder.relative_to(root).as_posix()
    with factory() as db:
        assert scan_library(db, library_id, compute_dir_sizes=False)["status"] == "completed"
        # M3 discovers the independent maps. Seed the folder and text records that M5 will discover.
        assets = {
            asset.relative_path: asset for asset in db.scalars(select(Asset).where(Asset.library_id == library_id))
        }
        library = assets[f"{relative}/maps/OakAlbedo.png"].library
        for path, format_name in ((relative, "extracted_folder"), (f"{relative}/attribution.txt", "txt")):
            name = path.rsplit("/", 1)[-1]
            asset = Asset(library_id=library_id, relative_path=path, title=name, slug=name,
                          original_name=name, package_format=format_name)
            db.add(asset)
            db.flush()
            sync_physical_item(db, library, asset)
            sync_asset_fts(db, asset.id)
            assets[path] = asset
        db.flush()
        parent = assets[relative]
        candidate = assets[f"{relative}/OakCandidate.png"]
        db.add(CatalogRelationship(
            id=str(uuid4()), parent_id=parent.id, occurrence_id=candidate.id, role="delivery_payload",
            method="fixture", evidence="Pending review", evidence_revision="candidate", confidence=0.5,
            decision="suggested",
        ))
        artist = db.scalar(select(User).where(User.username == "artist"))
        download_token, _ = create_api_token(db, artist, "fixture download", ["download"])
        export_token, _ = create_api_token(db, artist, "fixture export", ["export"])
        ids = {path.removeprefix(f"{relative}/"): asset.id for path, asset in assets.items()}
    endpoint = f"/api/downloads/assets/{ids[relative]}/bundle"
    request = {
        "payload_ids": [ids["maps/OakAlbedo.png"], ids["maps/OakNormal.png"]],
        "attribution_ids": [ids["attribution.txt"]],
    }
    approval = client.put(endpoint + "-manifest", json=request)
    assert approval.status_code == 200, approval.text
    return client, factory, folder, endpoint, ids, request, download_token, export_token


def _bearer(token):
    return {"Authorization": f"Bearer {token}"}


def _snapshot(folder):
    return {
        path.relative_to(folder).as_posix(): (path.read_bytes(), path.stat().st_mtime_ns)
        for path in folder.rglob("*") if path.is_file()
    }


def test_approved_folder_bundle_delivers_exact_files_with_attribution(material_folder):
    client, _, folder, endpoint, ids, request, download_token, export_token = material_folder
    before = _snapshot(folder)
    result = client.get("/api/assets", params={"q": "OakAlbedo"}).json()
    assert ids["maps/OakAlbedo.png"] in {asset["id"] for asset in result["items"]}
    original = client.get(f"/api/downloads/assets/{ids['maps/OakAlbedo.png']}")
    assert original.content == before["maps/OakAlbedo.png"][0]
    parent_id = endpoint.split("/")[-2]
    assert client.get(f"/api/assets/{parent_id}").json()["component_bundle_url"] == endpoint
    result = client.get(endpoint, headers=_bearer(download_token))
    assert result.status_code == 200, result.text
    assert result.headers["Cache-Control"] == "private, no-store"
    with ZipFile(io.BytesIO(result.content)) as archive:
        expected_names = {"maps/OakAlbedo.png", "maps/OakNormal.png", "attribution.txt"}
        assert set(archive.namelist()) == expected_names
        assert {name: archive.read(name) for name in archive.namelist()} == {
            name: before[name][0] for name in expected_names
        }
    assert client.get(endpoint, headers=_bearer(export_token)).status_code == 403
    assert client.put(endpoint + "-manifest", headers=_bearer(download_token), json=request).status_code == 403
    assert _snapshot(folder) == before


def test_folder_bundle_fails_closed_on_missing_attribution_and_revoked_member(material_folder, monkeypatch):
    client, factory, folder, endpoint, ids, _, download_token, _ = material_folder
    attribution = folder / "attribution.txt"
    saved = attribution.read_bytes()
    attribution.unlink()
    failed = client.get(endpoint, headers=_bearer(download_token))
    assert failed.status_code == 503 and failed.headers["content-type"].startswith("application/json")
    attribution.write_bytes(saved)

    stage = downloads.stage_folder_bundle

    def revoke_after_copy(plan):
        output = stage(plan)
        with factory() as db:
            occurrence = db.get(CatalogOccurrence, ids["attribution.txt"])
            occurrence.license_status = "restricted"
            occurrence.allowed_operations_json = json.dumps(["search"])
            db.commit()
        return output

    with monkeypatch.context() as injected:
        injected.setattr(downloads, "stage_folder_bundle", revoke_after_copy)
        assert client.get(endpoint, headers=_bearer(download_token)).status_code == 404
    assert client.get(endpoint, headers=_bearer(download_token)).status_code == 404
    parent_id = endpoint.split("/")[-2]
    assert "component_bundle_url" not in client.get(f"/api/assets/{parent_id}").json()


def test_deleted_relationship_cannot_turn_required_bundle_into_partial_result(material_folder):
    client, factory, _, endpoint, ids, _, download_token, _ = material_folder
    with factory() as db:
        attribution = db.get(Asset, ids["attribution.txt"])
        db.delete(attribution)
        db.commit()
    assert client.get(endpoint, headers=_bearer(download_token)).status_code == 404
