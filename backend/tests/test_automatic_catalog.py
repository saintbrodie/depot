"""Initial M5 coverage for independent sources in a disorganized synthetic share."""

from __future__ import annotations

import gzip
import io
import json
import shutil
import time
from pathlib import Path
from zipfile import ZipFile

import pytest
from PIL import Image
from sqlalchemy import func, select

from app.config import get_settings
from app.core.security import create_api_token
from app.models import Asset, Library, User
from app.models.catalog import CatalogItem, CatalogLibraryGrant, CatalogLibraryPolicy, CatalogOccurrence, CatalogRelationship
from app.services.catalog import deduplicated_storage_bytes, sync_physical_item
from app.services.creative_formats import Classification, classify_file
from app.services.discovery import DiscoveredAsset, describe_discovery
from app.services.handler_contracts import DiscoveryResult, ScanCoverage, ScanStatus
from app.services.indexer import reindex_single_asset, scan_library
from test_photography_handler import write_bayer_dng, write_jpeg, write_sidecar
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


def test_reviewed_policy_conversion_and_subtree_hints_preserve_existing_catalog(app_client, tmp_path):
    client, factory, _ = app_client
    _login(client)
    root = tmp_path / "Policy fixture"
    hinted = root / "Packages" / "Loose Payload"
    bypass = root / "Override" / "Another Payload"
    for folder in (hinted, bypass):
        folder.mkdir(parents=True)
        (folder / "Fixture.uasset").write_bytes(b"\xc1\x83\x2a\x9e synthetic asset header")
    with Image.new("RGB", (20, 10), "red") as image:
        image.save(root / "Original.jpg")
    photo = client.post("/api/libraries", json={
        "name": root.name, "root_path": str(root), "library_type": "photography",
    })
    assert photo.status_code == 201
    library_id = photo.json()["id"]
    with factory() as db:
        assert scan_library(db, library_id)["status"] == "completed"
        before = db.scalar(select(Asset).where(Asset.library_id == library_id)).id
    title = client.patch(f"/api/assets/{before}", json={"title": "Manual photo title"})
    assert title.status_code == 200
    body = {"discovery_config": {"discovery_hint": "unreal", "subtree_hints": {"Override": "automatic"}}}
    endpoint = f"/api/libraries/{library_id}/discovery-policy"
    dry = client.post(endpoint + "/preview", json=body)
    assert dry.status_code == 200, dry.text
    report = dry.json()
    assert report["current_mode"] == "photography" and report["matched_count"] == 1
    assert report["new_count"] == 2 and report["can_apply"]
    # Any change in the observed input invalidates the confirmation.
    (root / "Late.txt").write_bytes(b"new synthetic reference")
    rejected = client.post(endpoint + "/apply", json={**body, "confirmation": report["confirmation"]})
    assert rejected.status_code == 409
    with factory() as db:
        assert db.get(Library, library_id).library_type == "photography"
    report = client.post(endpoint + "/preview", json=body).json()
    applied = client.post(endpoint + "/apply", json={**body, "confirmation": report["confirmation"]})
    assert applied.status_code == 200, applied.text
    assert applied.json()["library_type"] == "automatic"
    with factory() as db:
        assert db.scalars(select(Asset.id).where(Asset.library_id == library_id)).all() == [before]
        assert scan_library(db, library_id)["status"] == "completed"
        by_path = {asset.relative_path: asset for asset in db.scalars(select(Asset).where(Asset.library_id == library_id))}
        assert by_path["Original.jpg"].id == before and by_path["Original.jpg"].title == "Manual photo title"
        assert "Packages/Loose Payload" in by_path
        assert "Override/Another Payload/Fixture.uasset" in by_path
        assert "Override/Another Payload" not in by_path


def test_exclusion_policy_takes_effect_before_scan_and_keeps_source_identity(app_client, tmp_path):
    client, factory, _ = app_client
    _login(client)
    root = tmp_path / "Exclusion fixture"
    (root / "Restricted").mkdir(parents=True)
    source = root / "Restricted" / "Notes.txt"
    source.write_bytes(b"read-only fixture")
    library_id = _create(client, root)
    with factory() as db:
        assert scan_library(db, library_id)["status"] == "completed"
        source_id = db.scalar(select(Asset.id).where(Asset.library_id == library_id))
    body = {"discovery_config": {"exclude_paths": ["Restricted"]}}
    endpoint = f"/api/libraries/{library_id}/discovery-policy"
    report = client.post(endpoint + "/preview", json=body).json()
    assert report["existing_without_match"] == 1 and report["observed_count"] == 0
    assert client.get(f"/api/downloads/assets/{source_id}").status_code == 200
    applied = client.post(endpoint + "/apply", json={**body, "confirmation": report["confirmation"]})
    assert applied.status_code == 200, applied.text
    assert client.get(f"/api/downloads/assets/{source_id}").status_code == 404
    assert client.get(f"/api/assets/{source_id}").status_code == 404
    with factory() as db:
        assert scan_library(db, library_id)["status"] == "completed"
        assert db.get(Asset, source_id).availability_status == "available"
    assert source.read_bytes() == b"read-only fixture"


def test_policy_preview_refuses_overlapping_existing_package_boundaries(app_client, tmp_path):
    client, factory, _ = app_client
    _login(client)
    root = tmp_path / "Boundary fixtures"
    project = root / "Project"
    project.mkdir(parents=True)
    (project / "Project.uproject").write_text('{"FileVersion":3,"EngineAssociation":"5.4"}', encoding="utf-8")
    with Image.new("RGB", (20, 10)) as image:
        image.save(project / "Prior standalone.jpg")
    lib = client.post("/api/libraries", json={
        "name": root.name, "root_path": str(root), "library_type": "photography",
    })
    assert lib.status_code == 201
    library_id = lib.json()["id"]
    with factory() as db:
        assert scan_library(db, library_id)["discovered"] == 1
    preview = client.post(f"/api/libraries/{library_id}/discovery-policy/preview", json={})
    assert preview.status_code == 200
    report = preview.json()
    assert report["boundary_conflicts"] == 1
    assert report["boundary_conflict_samples"] == ["Project/Prior standalone.jpg"]
    assert report["confirmation"] is None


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


_PREMIERE_SAMPLE = b'<PremiereData Version="3"><Project ObjectID="1" Version="12"/></PremiereData>'
_ILLUSTRATOR_SAMPLE = (
    b"%PDF-1.7\n% Synthetic catalog fixture\n"
    b"1 0 obj\n<< /PieceInfo << /Illustrator << /AIPrivateData1 2 0 R >> >> >>\nendobj\n%%EOF"
)


@pytest.mark.parametrize(("name", "sample", "fmt", "confidence", "evidence"), [
    ("art.ai", _ILLUSTRATOR_SAMPLE, "ai", "high", "illustrator_private_data"),
    ("renamed.bin", _ILLUSTRATOR_SAMPLE, "ai", "high", "illustrator_private_data"),
    ("preserve-editing.pdf", _ILLUSTRATOR_SAMPLE, "pdf", "high", "illustrator_private_data"),
    ("plain.pdf", b"%PDF-1.7\n<< /Creator (Adobe Illustrator) >>\n%%EOF", "pdf", "high", "signature"),
    ("ambiguous.ai", b"%PDF-1.7\n%%EOF", "ai", "tentative", "pdf_container_extension_only"),
    ("near-miss.pdf", b"%PDF-1.7\n<< /AIPrivateDataUnrelated 2 0 R >>\n%%EOF", "pdf", "high", "signature"),
    ("broken.ai", b"%PDF-/AIPrivateData1 2 0 R", "pdf", "tentative", "pdf_header_invalid"),
    ("truncated.ai", _ILLUSTRATOR_SAMPLE.removesuffix(b"%%EOF"), "pdf", "tentative", "pdf_truncated"),
])
def test_illustrator_evidence_keeps_pdf_container(name, sample, fmt, confidence, evidence):
    result = classify_file(name, sample, complete=True)
    assert (result.format, result.container, result.confidence, result.evidence) == (fmt, "pdf", confidence, evidence)
    has_illustrator = fmt == "ai" or evidence == "illustrator_private_data"
    assert result.applications == (("adobe-illustrator",) if has_illustrator else ())
    assert result.kind == ("vector" if fmt == "ai" else "document")


@pytest.mark.parametrize(("name", "payload", "complete", "fmt", "evidence"), [
    ("edit.prproj", _PREMIERE_SAMPLE, True, "prproj", "premiere_project_structure"),
    ("edit.prproj", gzip.compress(_PREMIERE_SAMPLE), True, "prproj", "premiere_project_structure"),
    ("renamed.gz", gzip.compress(_PREMIERE_SAMPLE), True, "prproj", "premiere_project_structure"),
    ("notes.gz", gzip.compress(b"fixture notes"), True, "gz", "signature"),
    ("near-miss.prproj", gzip.compress(b'<PremiereData Version="3"><Project/></PremiereData>'),
     True, "gz", "premiere_structure_unconfirmed"),
    ("truncated.prproj", gzip.compress(_PREMIERE_SAMPLE)[:-8], True, "gz", "premiere_invalid_gzip"),
    ("partial.prproj", gzip.compress(_PREMIERE_SAMPLE), False, "gz", "premiere_input_limit"),
    ("ratio.prproj", gzip.compress(_PREMIERE_SAMPLE + b" " * 50000), True, "gz", "premiere_inflation_limit"),
    ("depth.prproj", b"<level>" * 65 + b"</level>" * 65, True, "unknown", "premiere_depth_limit"),
    ("external.prproj", b'<!DOCTYPE PremiereData SYSTEM "fixture.dtd">' + _PREMIERE_SAMPLE,
     True, "unknown", "premiere_doctype"),
])
def test_premiere_probe_requires_bounded_project_structure(name, payload, complete, fmt, evidence):
    result = classify_file(name, payload, complete=complete)
    assert (result.format, result.evidence) == (fmt, evidence)
    if fmt == "prproj":
        assert result.container == ("gz" if payload.startswith(b"\x1f\x8b") else "xml")
        assert result.confidence == "high"
        assert result.applications == ("adobe-premiere-pro",)
    else:
        assert not result.applications


def test_targeted_format_reclassification_preserves_catalog_ids_and_source(app_client, tmp_path, monkeypatch):
    client, factory, _ = app_client
    root = tmp_path / "Format evidence"
    root.mkdir()
    (root / "Illustration.bin").write_bytes(_ILLUSTRATOR_SAMPLE)
    (root / "Edit.prproj").write_bytes(gzip.compress(_PREMIERE_SAMPLE))
    snapshot = _snapshot(root)
    _login(client)
    library_id = _create(client, root)

    with monkeypatch.context() as patch, factory() as db:
        from app.services import automatic_discovery

        old_formats = {
            "Illustration.bin": Classification("pdf", "document", (), "signature_overrides_extension", "high"),
            "Edit.prproj": Classification("gz", "archive", (), "signature_overrides_extension", "high"),
        }
        patch.setattr(automatic_discovery, "classify_file", lambda name, *_args, **_kwargs: old_formats[name])
        assert scan_library(db, library_id)["discovered"] == 2
        ids = dict(db.execute(select(Asset.relative_path, Asset.id).where(Asset.library_id == library_id)).all())

    with factory() as db:
        for name, fmt, kind, container, extension in (
            ("Illustration.bin", "ai", "vector", "pdf", "bin"),
            ("Edit.prproj", "prproj", "video_project", "gz", "prproj"),
        ):
            asset_id = ids[name]
            assert reindex_single_asset(db, asset_id)["status"] == "completed"
            item = db.get(CatalogItem, asset_id)
            assert (item.asset_id, item.format, item.kind, item.handler_revision) == (asset_id, fmt, kind, "2")
            assert db.get(CatalogOccurrence, asset_id).container_asset_id == asset_id
            detail = client.get(f"/api/assets/{asset_id}").json()
            creative = detail["technical_metadata"]["creative"]
            assert (creative["format"], creative["container"], creative["extension"]) == (fmt, container, extension)
            assert detail["capabilities"]["native_export"] == "unsupported"
    assert _snapshot(root) == snapshot


def test_mixed_project_relationships_and_review_decisions(app_client, tmp_path):
    client, factory, _ = app_client
    root = tmp_path / "Mixed relationships"
    files = {
        "Projects/PropA/PropA.gltf": json.dumps({
            "asset": {"version": "2.0"},
            "images": [{"uri": "../../Textures/SharedOak.png"}, {"uri": "data:image/png;base64,AA=="}],
        }).encode(),
        "Projects/PropB/PropB.mtl": b"newmtl Oak\nmap_Kd ../../Textures/SharedOak.png\n",
        "Video/Clip.mp4": b"\x00\x00\x00\x18ftypisom\x00\x00\x02\x00isom",
        "Video/Clip_proxy.mp4": b"\x00\x00\x00\x18ftypisom\x00\x00\x02\x00isom",
        "Maps/Furniture.blend": b"BLENDERfixture",
        "Maps/Unrelated.wav": b"RIFF\x00\x00\x00\x00WAVE",
        "Other/Clip_proxy.mp4": b"\x00\x00\x00\x18ftypisom\x00\x00\x02\x00isom",
        "Templates/Motion.mogrt": b"placeholder",
        "Random/Projects/Synthetic/Synthetic.uproject": b'{"FileVersion":3,"EngineAssociation":"5.4"}',
        "Random/Projects/Synthetic/Content/Map.umap": b"fixture",
    }
    for rel, content in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
    for rel in (
        "Textures/SharedOak.png",
        "Maps/Furniture_screenshot.png",
        "Other/Furniture_screenshot.png",
        "Random/Projects/Synthetic_screenshot.png",
    ):
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        with Image.new("RGB", (24, 16), "teal") as image:
            image.save(path)

    _login(client)
    library_id = _create(client, root)
    dry = client.post(f"/api/libraries/{library_id}/dry-run", json={})
    assert dry.status_code == 200, dry.text
    rels = {(r["parent_key"], r["child_key"], r["role"]) for r in dry.json()["relationships"]}
    assert ("Projects/PropA/PropA.gltf", "Textures/SharedOak.png", "shared_texture") in rels
    assert ("Projects/PropB/PropB.mtl", "Textures/SharedOak.png", "shared_texture") in rels
    assert ("Video/Clip.mp4", "Video/Clip_proxy.mp4", "proxy") in rels
    assert ("Maps/Furniture.blend", "Maps/Furniture_screenshot.png", "screenshot") in rels
    assert ("Random/Projects/Synthetic", "Random/Projects/Synthetic_screenshot.png", "screenshot") in rels
    # Unrelated namesakes in another folder and unrelated siblings must not link.
    assert not any("Other/" in parent or "Other/" in child for parent, child, _ in rels)
    assert not any("Unrelated.wav" in parent or "Unrelated.wav" in child for parent, child, _ in rels)
    with factory() as db:
        assert db.scalar(select(func.count()).select_from(CatalogRelationship)) == 0

    with factory() as db:
        assert scan_library(db, library_id, compute_dir_sizes=False)["status"] == "completed"
        by_path = {a.relative_path: a.id for a in db.scalars(select(Asset).where(Asset.library_id == library_id))}

    # Multiple compatible applications recorded independently.
    assert set(client.get(f"/api/assets/{by_path['Templates/Motion.mogrt']}").json()["applications"]) >= {
        "adobe-after-effects", "adobe-premiere-pro",
    }
    assert set(client.get(f"/api/assets/{by_path['Projects/PropA/PropA.gltf']}").json()["applications"]) >= {
        "blender", "maya",
    }

    # Non-admin cannot access relationship review queue.
    _login(client, "artist")
    assert client.get("/api/admin/relationships/review").status_code == 403
    _login(client, "admin")

    reviews = client.get("/api/admin/relationships/review").json()["items"]
    assert len(reviews) == 5
    by_key = {(r["parent_path"], r["child_path"], r["role"]): r for r in reviews}
    tex_review = by_key[("Projects/PropA/PropA.gltf", "Textures/SharedOak.png", "shared_texture")]
    proxy_review = by_key[("Video/Clip.mp4", "Video/Clip_proxy.mp4", "proxy")]
    assert client.post(f"/api/admin/relationships/review/{tex_review['id']}", json={"decision": "accepted"}).status_code == 200
    assert client.post(f"/api/admin/relationships/review/{proxy_review['id']}", json={"decision": "rejected"}).status_code == 200
    assert client.post(f"/api/admin/relationships/review/{tex_review['id']}", json={"decision": "rejected"}).status_code == 409

    # Rescan preserves both review decisions and creates no duplicates.
    with factory() as db:
        assert scan_library(db, library_id, compute_dir_sizes=False)["status"] == "completed"
    after_reviews = client.get("/api/admin/relationships/review").json()["items"]
    assert {(r["parent_path"], r["child_path"], r["role"]) for r in after_reviews} == (
        set(by_key) - {
            ("Projects/PropA/PropA.gltf", "Textures/SharedOak.png", "shared_texture"),
            ("Video/Clip.mp4", "Video/Clip_proxy.mp4", "proxy"),
        }
    )

    prop_a_detail = client.get(f"/api/assets/{by_path['Projects/PropA/PropA.gltf']}").json()
    assert any(
        rel["related_asset_id"] == by_path["Textures/SharedOak.png"] and rel["role"] == "shared_texture"
        for rel in prop_a_detail["relationships"]
    )
    # Approving relationship leaves shared texture identity and rights independent.
    oak_id = by_path["Textures/SharedOak.png"]
    with factory() as db:
        assert db.get(Asset, oak_id) is not None
        occurrence = db.get(CatalogOccurrence, oak_id)
        occurrence.allowed_operations_json = "[]"
        occurrence.license_status = "restricted"
        db.commit()
    prop_a_detail = client.get(f"/api/assets/{by_path['Projects/PropA/PropA.gltf']}").json()
    assert all(rel["related_asset_id"] != oak_id for rel in prop_a_detail["relationships"])


def test_nested_package_byte_rollup_does_not_double_count(app_client, tmp_path):
    client, factory, _ = app_client
    root = tmp_path / "Byte rollup fixtures"
    kit_dir = root / "Projects" / "Kit"
    (kit_dir / "Textures").mkdir(parents=True)
    (kit_dir / "Kit.uproject").write_bytes(b'{"FileVersion":3,"EngineAssociation":"5.4"}')
    oak = kit_dir / "Textures" / "Oak.png"
    oak.write_bytes(b"X" * 3000)
    (root / "Loose").mkdir()
    ref = root / "Loose" / "Ref.txt"
    ref.write_bytes(b"Y" * 1200)
    kit_bytes = sum(path.stat().st_size for path in kit_dir.rglob("*") if path.is_file())
    expected_total = kit_bytes + ref.stat().st_size

    # Pure helper check: nested child inside package does not double-count,
    # and zero-byte anchor rolls up nested members.
    assert deduplicated_storage_bytes([
        ("lib", "Projects/Kit", kit_bytes),
        ("lib", "Projects/Kit/Textures/Oak.png", 3000),
        ("lib", "Loose/Ref.txt", 1200),
    ]) == expected_total
    assert deduplicated_storage_bytes([
        ("lib", "Folder", 0),
        ("lib", "Folder/A.png", 2000),
        ("lib", "Folder/B.png", 1500),
    ]) == 3500

    # Dry-run report deduplicates overlapping package + nested member bytes.
    synthetic_items = (
        DiscoveredAsset(
            relative_path="Projects/Kit", title="Kit", original_name="Kit", slug="kit",
            category_slug="complete-projects", subcategory=None, package_format="uproject",
            total_size_bytes=kit_bytes, file_count=2, source_mtime=None, content_fingerprint="a",
        ),
        DiscoveredAsset(
            relative_path="Projects/Kit/Textures/Oak.png", title="Oak", original_name="Oak.png", slug="oak",
            category_slug="textures", subcategory=None, package_format="png",
            total_size_bytes=3000, file_count=1, source_mtime=None, content_fingerprint="b",
        ),
        DiscoveredAsset(
            relative_path="Loose/Ref.txt", title="Ref", original_name="Ref.txt", slug="ref",
            category_slug="miscellaneous", subcategory=None, package_format="txt",
            total_size_bytes=1200, file_count=1, source_mtime=None, content_fingerprint="c",
        ),
    )
    report = describe_discovery(str(root), DiscoveryResult(synthetic_items, ScanCoverage(ScanStatus.COMPLETE)), time.perf_counter())
    assert report.total_size_bytes == expected_total

    _login(client)
    library_id = _create(client, root)
    with factory() as db:
        scan = scan_library(db, library_id, compute_dir_sizes=True)
        assert scan["status"] == "completed"
        assert scan["total_size_bytes"] == expected_total
        # Seed an independently cataloged nested member inside Projects/Kit.
        library = db.get(Library, library_id)
        member = Asset(
            library_id=library_id, relative_path="Projects/Kit/Textures/Oak.png",
            title="Oak", slug="oak", original_name="Oak.png", package_format="png",
            total_size_bytes=3000, file_count=1, availability_status="available",
        )
        db.add(member)
        db.flush()
        sync_physical_item(db, library, member, kind="image", handler_id="automatic")
        library.total_size_bytes = deduplicated_storage_bytes(
            db.execute(select(Asset.library_id, Asset.relative_path, Asset.total_size_bytes)
                       .where(Asset.library_id == library_id)).all()
        )
        db.commit()
        other_bytes = sum(
            a.total_size_bytes for a in db.scalars(select(Asset).where(Asset.library_id != library_id))
        )

    libs = {lib["id"]: lib for lib in client.get("/api/libraries").json()["items"]}
    assert libs[library_id]["total_size_bytes"] == expected_total
    dashboard = client.get("/api/admin/dashboard").json()
    assert dashboard["totals"]["storage_bytes"] == expected_total + other_bytes

    # Restrict kit package and sibling Ref.txt so artist only sees nested member.
    with factory() as db:
        for rel in ("Projects/Kit", "Loose/Ref.txt"):
            row = db.scalar(select(Asset).where(Asset.library_id == library_id, Asset.relative_path == rel))
            occ = db.get(CatalogOccurrence, row.id)
            occ.allowed_operations_json = "[]"
            occ.license_status = "restricted"
        db.commit()

    _login(client, "artist")
    artist_libs = {lib["id"]: lib for lib in client.get("/api/libraries").json()["items"]}
    assert artist_libs[library_id]["total_size_bytes"] == 3000


def test_m51_format_signatures_and_m53_decoder_independence(app_client, tmp_path, monkeypatch):
    client, factory, _ = app_client
    root = tmp_path / "Format coverage"
    root.mkdir()

    # Representative decoded images + RAW + sidecar
    write_jpeg(root / "Photo.jpg")
    with Image.new("RGB", (32, 24), "navy") as image:
        image.save(root / "Sample.png", format="PNG")
        image.save(root / "Sample.webp", format="WEBP")
        image.save(root / "Sample.tif", format="TIFF")
        image.save(root / "Sample.bmp", format="BMP")
    write_bayer_dng(root / "Capture.dng")
    write_sidecar(root / "Capture.xmp")

    # Signature-verified files across families
    signature_files = {
        "Doc.pdf": b"%PDF-1.7\nfixture",
        "Misleading.jpg": b"%PDF-1.7\nmisleading extension",
        "Design.psd": b"8BPS\0\1fixture",
        "Large.psb": b"8BPS\0\2fixture",
        "Scene.blend": b"BLENDERfixture",
        "Mesh.glb": b"glTF\x02\x00\x00\x00fixture",
        "Mesh.fbx": b"Kaydara FBX Binary  \x00fixture",
        "Scene.usda": b"#usda 1.0\n",
        "Audio.wav": b"RIFF\0\0\0\0WAVEfixture",
        "Audio.flac": b"fLaCfixture",
        "Audio.ogg": b"OggSfixture",
        "Audio.aiff": b"FORM\0\0\0\0AIFFfixture",
        "Audio.mp3": b"ID3\x04\x00fixture",
        "Clip.webm": b"\x1a\x45\xdf\xa3fixture",
        "Map.dds": b"DDS fixture",
        "Map.exr": b"\x76\x2f\x31\x01fixture",
        "Env.hdr": b"#?RADIANCE\nfixture",
        "Font.otf": b"OTTOfixture",
        "Font.woff2": b"wOF2fixture",
        "Font.ttc": b"ttcffixture",
        "Pack.7z": b"\x37\x7a\xbc\xaf\x27\x1c\x00\x04fixture",
        "Pack.rar": b"Rar!\x1a\x07\x01\x00fixture",
        "Workflow.json": json.dumps({"nodes": [{"id": 1, "type": "Fixture"}], "links": []}).encode(),
        "Notes.json": b'{"note":"plain"}',
        "Unknown.xyzq": b"opaque unknown bytes",
    }
    for name, content in signature_files.items():
        (root / name).write_bytes(content)
    with ZipFile(root / "Archive.zip", "w") as archive:
        archive.writestr("ordinary.txt", b"zip payload")

    # Placeholder extension-only files (tentative L1 only)
    placeholder_files = [
        "Pending.cr3", "Comp.aep", "Edit.prproj", "Motion.mogrt", "Paint.spp",
        "Graph.sbsar", "Grade.drp", "Level.unity", "Slides.potx", "Brief.docx",
        "Look.cube", "Brush.abr", "Action.atn", "Footage.mxf", "Logo.svg",
        "Vector.ai", "Layout.indd", "Readme.txt",
    ]
    for name in placeholder_files:
        (root / name).write_bytes(b"placeholder")

    _login(client)
    library_id = _create(client, root)

    # First scan with optional decoders disabled
    monkeypatch.setenv("DEPOT_OPTIONAL_DECODERS_ENABLED", "false")
    get_settings.cache_clear()
    try:
        with factory() as db:
            assert scan_library(db, library_id, compute_dir_sizes=False)["status"] == "completed"
            disabled_ids = {a.relative_path: a.id for a in db.scalars(select(Asset).where(Asset.library_id == library_id))}
            disabled_meta = {
                a.relative_path: (
                    a.package_format,
                    client.get(f"/api/assets/{a.id}").json()["catalog_kind"],
                    tuple(client.get(f"/api/assets/{a.id}").json()["applications"]),
                )
                for a in db.scalars(select(Asset).where(Asset.library_id == library_id))
            }
        for name in ("Photo.jpg", "Sample.png", "Sample.webp", "Sample.tif", "Sample.bmp", "Capture.dng"):
            detail = client.get(f"/api/assets/{disabled_ids[name]}").json()
            assert detail["capabilities"]["preview"] == "decoder_unavailable"
            assert detail["primary_preview_url"] is None
            assert client.get(detail["download_url"]).content == (root / name).read_bytes()
    finally:
        monkeypatch.setenv("DEPOT_OPTIONAL_DECODERS_ENABLED", "true")
        get_settings.cache_clear()

    # Rescan with optional decoders enabled: identical L1 inventory and IDs
    with factory() as db:
        assert scan_library(db, library_id, compute_dir_sizes=False)["status"] == "completed"
        enabled_ids = {a.relative_path: a.id for a in db.scalars(select(Asset).where(Asset.library_id == library_id))}
        enabled_meta = {
            a.relative_path: (
                a.package_format,
                client.get(f"/api/assets/{a.id}").json()["catalog_kind"],
                tuple(client.get(f"/api/assets/{a.id}").json()["applications"]),
            )
            for a in db.scalars(select(Asset).where(Asset.library_id == library_id))
        }
    assert enabled_ids == disabled_ids
    assert enabled_meta == disabled_meta

    for name in ("Photo.jpg", "Sample.png", "Sample.webp", "Sample.tif", "Sample.bmp", "Capture.dng"):
        detail = client.get(f"/api/assets/{enabled_ids[name]}").json()
        assert detail["capabilities"]["preview"] == "available"
        thumb = client.get(detail["primary_preview_url"])
        assert thumb.status_code == 200
        with Image.open(io.BytesIO(thumb.content)) as preview:
            assert preview.format == "WEBP"

    misleading = client.get(f"/api/assets/{enabled_ids['Misleading.jpg']}").json()
    assert misleading["package_format"] == "pdf"
    assert misleading["technical_metadata"]["discovery_reason"] == "signature_overrides_extension"
    for name in placeholder_files:
        detail = client.get(f"/api/assets/{enabled_ids[name]}").json()
        if name == "Pending.cr3":
            assert detail["capabilities"]["preview"] == "decoder_unavailable"
            assert detail["capabilities"]["native_export"] == "unsupported"
        else:
            creative = detail["technical_metadata"]["creative"]
            assert creative["confidence"] == "tentative"
            assert detail["technical_metadata"]["discovery_reason"] == "extension_only"
            assert detail["capabilities"]["preview"] == "unsupported"
            assert detail["capabilities"]["native_export"] == "unsupported"


def test_m55_contextual_facets_denied_subtree_and_zip_component_search(app_client, tmp_path):
    client, factory, _ = app_client
    root = tmp_path / "Messy share"
    for rel in ("Graphics/Identical.png", "Branding/Identical.png"):
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        with Image.new("RGB", (24, 24), "coral") as image:
            image.save(path)
    # Force byte-identical contents across folders.
    (root / "Branding" / "Identical.png").write_bytes((root / "Graphics" / "Identical.png").read_bytes())

    secret_dir = root / "Secret"
    secret_dir.mkdir(parents=True)
    (secret_dir / "PrivateLogo.svg").write_bytes(b'<svg xmlns="http://www.w3.org/2000/svg"/>')
    with ZipFile(secret_dir / "HiddenPack.zip", "w") as archive:
        archive.writestr("secret/Plan.txt", b"confidential fixture")

    archive_dir = root / "Archive"
    archive_dir.mkdir(parents=True)
    oak_bytes = b"identical oak albedo bytes"
    with ZipFile(archive_dir / "KitA.zip", "w") as archive:
        archive.writestr("maps/OakAlbedo.png", oak_bytes)
        archive.writestr("LICENSE.txt", b"KitA attribution bytes")
    with ZipFile(archive_dir / "KitB.zip", "w") as archive:
        archive.writestr("maps/OakAlbedo.png", oak_bytes)

    _login(client)
    library_id = _create(client, root, exclude_paths=["Secret"])

    # Dry run agrees with full scan on loose + container classification.
    dry = client.post(f"/api/libraries/{library_id}/dry-run", json={}).json()
    dry_classes = {s["relative_path"]: (s["kind"], s["package_format"]) for s in dry["sample_assets"]}
    with factory() as db:
        assert scan_library(db, library_id, compute_dir_sizes=False)["status"] == "completed"
        assets = {a.relative_path: a for a in db.scalars(select(Asset).where(Asset.library_id == library_id))}
        assert "Secret/PrivateLogo.svg" not in assets
        assert "Secret/HiddenPack.zip" not in assets
        assert assets["Graphics/Identical.png"].id != assets["Branding/Identical.png"].id
        # Targeted reindex keeps classification consistent.
        assert reindex_single_asset(db, assets["Archive/KitA.zip"].id)["status"] == "completed"
    for rel, expected in dry_classes.items():
        detail = client.get(f"/api/assets/{assets[rel].id}").json()
        assert (detail["catalog_kind"], detail["package_format"]) == expected

    # Contextual facets scoped to library_id exclude Unreal library facets & denied subtrees.
    listing = client.get("/api/assets", params={"library_id": library_id}).json()
    folder_facets = {entry["value"]: entry["count"] for entry in listing["facets"]["folders"]}
    assert folder_facets == {"Archive": 2, "Branding": 1, "Graphics": 1}
    assert "Secret" not in str(listing["facets"])
    assert all(entry["value"] != "unreal" for entry in listing["facets"]["applications"])
    assert client.get("/api/assets", params={"library_id": library_id, "folder": "Archive"}).json()["total"] == 2

    # Independent ZIP component search returns distinct member IDs matching zip-members endpoint.
    comp_resp = client.get("/api/assets/components", params={"q": "OakAlbedo", "library_id": library_id}).json()
    assert comp_resp["total"] == 2
    by_container = {item["container_asset_id"]: item for item in comp_resp["items"]}
    kit_a_id, kit_b_id = assets["Archive/KitA.zip"].id, assets["Archive/KitB.zip"].id
    assert by_container[kit_a_id]["id"] != by_container[kit_b_id]["id"]
    kit_a_members = {m["name"]: m["id"] for m in client.get(f"/api/assets/{kit_a_id}/zip-members").json()["members"]}
    assert by_container[kit_a_id]["id"] == kit_a_members["maps/OakAlbedo.png"]

    combined = client.get("/api/assets", params={"q": "OakAlbedo", "library_id": library_id, "include_components": "true"}).json()
    assert combined["component_total"] == 2
    assert combined["component_facets"]["formats"] == [{"value": "png", "count": 2}]
    assert {c["id"] for c in combined["components"]} == {by_container[kit_a_id]["id"], by_container[kit_b_id]["id"]}
    main_files = {"q": "KitA.zip/maps/OakAlbedo.png", "library_id": library_id, "result_mode": "files"}
    exact = client.get("/api/assets", params=main_files).json()
    assert exact["component_total"] == 1
    assert exact["components"][0]["id"] == by_container[kit_a_id]["id"]
    assert client.get("/api/assets", params={**main_files, "folder": "Graphics"}).json()["component_total"] == 0
    assert client.get("/api/assets/components", params={"q": "Plan"}).json()["total"] == 0

    # Grant known license & export scope on KitA.zip, export using component ID.
    with factory() as db:
        admin = db.scalar(select(User).where(User.username == "admin"))
        occ = db.get(CatalogOccurrence, kit_a_id)
        occ.license_status = "known"
        occ.license_reference = "Synthetic fixture grant"
        occ.allowed_operations_json = '["search","download","export"]'
        token, _ = create_api_token(db, admin, "m55-export", ["search", "export", "download"])
        db.commit()
    auth = {"Authorization": f"Bearer {token}"}
    job_resp = client.post(
        f"/api/assets/{kit_a_id}/exports", json={"member_ids": [by_container[kit_a_id]["id"]]}, headers=auth,
    )
    assert job_resp.status_code == 202, job_resp.text
    job_id = job_resp.json()["job_id"]
    deadline = time.monotonic() + 10
    status = None
    while time.monotonic() < deadline:
        status = client.get(f"/api/jobs/{job_id}", headers=auth).json()
        if status["status"] not in {"queued", "running"}:
            break
        time.sleep(0.05)
    assert status and status["status"] == "ready"
    delivered = client.get(status["download_url"], headers=auth)
    assert delivered.status_code == 200
    with ZipFile(io.BytesIO(delivered.content)) as zf:
        assert set(zf.namelist()) == {"maps/OakAlbedo.png", "LICENSE.txt"}
        assert zf.read("maps/OakAlbedo.png") == oak_bytes

    # Restrict KitA's OakAlbedo member: hidden from search and denied on export, KitB stays visible.
    with factory() as db:
        member_occ = db.get(CatalogOccurrence, by_container[kit_a_id]["id"])
        member_occ.license_status = "restricted"
        member_occ.allowed_operations_json = "[]"
        db.commit()
    after = client.get("/api/assets/components", params={"q": "OakAlbedo", "library_id": library_id}).json()
    assert [item["container_asset_id"] for item in after["items"]] == [kit_b_id]
    after_facets = client.get("/api/assets", params={"q": "OakAlbedo", "library_id": library_id,
                                                   "include_components": "true"}).json()
    assert after_facets["component_total"] == 1
    assert after_facets["component_facets"]["formats"] == [{"value": "png", "count": 1}]
    assert client.get("/api/assets", params=main_files).json()["components"] == []
    assert client.post(
        f"/api/assets/{kit_a_id}/exports", json={"member_ids": [by_container[kit_a_id]["id"]]}, headers=auth,
    ).status_code == 404

    # Manual category edit survives forced rescan and does not propagate to siblings.
    gfx_id = assets["Graphics/Identical.png"].id
    brd_id = assets["Branding/Identical.png"].id
    assert client.patch(f"/api/assets/{gfx_id}", json={"category_slug": "textures"}).status_code == 200
    with factory() as db:
        assert scan_library(db, library_id, force=True, compute_dir_sizes=False)["status"] == "completed"
        assert db.get(Asset, gfx_id).category.slug == "textures"
        assert db.get(Asset, brd_id).category.slug != "textures"


def test_new_connection_defaults_to_automatic_while_legacy_stays_unreal(app_client, tmp_path):
    client, factory, _ = app_client
    _login(client)
    root = tmp_path / "Default automatic root"
    root.mkdir()
    created = client.post("/api/libraries", json={"name": root.name, "root_path": str(root)})
    assert created.status_code == 201, created.text
    assert created.json()["library_type"] == "automatic"
    with factory() as db:
        legacy = db.scalar(select(Library).where(Library.name == "Unreal Engine"))
        assert legacy is not None and legacy.library_type == "unreal"
