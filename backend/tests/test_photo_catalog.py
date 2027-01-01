"""Exercise photo discovery, organization and guarded delivery end to end."""

from __future__ import annotations

import io
import json
import os
from pathlib import Path

import pytest
from PIL import Image
from sqlalchemy import func, select

from app.config import get_settings
from app.core.security import create_api_token
from app.models import Asset, AssetPreview, AuditLog, User
from app.models.catalog import CatalogOccurrence, CatalogRelationship
from app.models.photography import PhotoLink
from app.services.indexer import reindex_single_asset, scan_library
from test_photography_handler import write_bayer_dng, write_jpeg, write_sidecar


def _body(response, status=200):
    assert response.status_code == status, response.text
    return response.json()


def _login(client, user="admin"):
    password = "test-admin-pass-123" if user == "admin" else "artist-pass-123"
    _body(client.post("/api/auth/login", json={"username": user, "password": password}))


def _library(client, root, kind="photography"):
    return _body(client.post("/api/libraries", json={
        "name": root.name, "library_type": kind, "root_path": str(root),
    }), 201)["id"]


def _scan(factory, library_id):
    with factory() as db:
        result = scan_library(db, library_id, compute_dir_sizes=False)
        assert result["status"] == "completed", result
        return result


def _files(factory, library_id):
    with factory() as db:
        return {
            asset.relative_path: asset.id
            for asset in db.scalars(select(Asset).where(Asset.library_id == library_id))
        }


def _sources(root: Path):
    return {
        path.relative_to(root).as_posix(): (path.stat().st_mtime_ns, path.read_bytes())
        for path in root.rglob("*") if path.is_file()
    }


def _grouped(client, **filters):
    return _body(client.get("/api/assets", params={"group_photos": "true", **filters}))


def _detail(client, asset_id):
    return _body(client.get(f"/api/assets/{asset_id}"))


def _photo_items(client, group_id):
    group = _body(client.get(f"/api/photos/{group_id}"))
    return {item["id"]: item for item in group["files"]}


def _tiff(path):
    with Image.new("RGB", (60, 40), "darkred") as image:
        image.save(path, format="TIFF")


def test_guest_can_manage_shared_photo_membership_when_enabled(app_client, tmp_path):
    client, factory, _ = app_client
    _login(client)
    root = tmp_path / "Visitor photo fixture"
    root.mkdir()
    write_jpeg(root / "Garden.JPG")
    write_bayer_dng(root / "Garden.DNG")
    write_sidecar(root / "Garden.xmp")
    library_id = _library(client, root)
    _scan(factory, library_id)
    group = _grouped(client, library_id=library_id)["items"][0]["photo_group"]
    collection = _body(client.post("/api/collections", json={"name": "Garden project"}), 201)
    endpoint = f"/api/photos/{group['id']}/collections/{collection['id']}"
    _body(client.patch("/api/auth/access-settings", json={
        "auth_required": False, "allow_guest_collection_editing": True,
    }))
    _body(client.post("/api/auth/logout"))

    _body(client.put(endpoint))
    _body(client.put(endpoint))
    items = _body(client.get(f"/api/collections/{collection['id']}"))["items"]
    assert [item["photo_group"]["id"] for item in items] == [group["id"]]
    _body(client.delete(endpoint))
    assert _body(client.get(f"/api/collections/{collection['id']}"))["items"] == []
    assert client.post(f"/api/photos/{group['id']}/favorite").status_code == 403


def test_original_download_supports_unicode_filenames_and_ranges(app_client, tmp_path):
    client, factory, _ = app_client
    _login(client)
    root = tmp_path / "Photo originals"
    root.mkdir()
    original = root / "夜明け.jpg"
    write_jpeg(original)
    library_id = _library(client, root)
    _scan(factory, library_id)
    asset_id = _files(factory, library_id)[original.name]
    url = f"/api/downloads/assets/{asset_id}"

    full = client.get(url)
    assert full.status_code == 200
    assert full.headers["Content-Disposition"] == "attachment; filename*=utf-8''%E5%A4%9C%E6%98%8E%E3%81%91.jpg"
    assert full.content == original.read_bytes()
    partial = client.get(url, headers={"Range": "bytes=4-11"})
    assert partial.status_code == 206
    assert partial.headers["Content-Range"] == f"bytes 4-11/{len(full.content)}"
    assert partial.content == full.content[4:12]


def test_mixed_photography_pilot_preserves_unreal_covers_and_distinct_edits(app_client, tmp_path):
    client, factory, _ = app_client
    _login(client)
    root = tmp_path / "Mixed fixture"
    root.mkdir()
    write_jpeg(root / "Garden.JPG")
    write_bayer_dng(root / "Garden.DNG")
    write_sidecar(root / "Garden.xmp")
    _tiff(root / "Garden-Edited.tiff")
    write_sidecar(root / "Garden-Edited.tiff.xmp")
    write_jpeg(root / "Garden-final.jpg")
    another = root / "Different capture"
    another.mkdir()
    write_jpeg(another / "Garden.JPG")
    for number in range(23):
        with Image.new("RGB", (20, 15), "darkgreen") as image:
            image.save(root / f"Still{number:02d}.png")
    package = root / "Unreal sample"
    (package / "Content").mkdir(parents=True)
    (package / "Fixture.uproject").write_text('{"FileVersion":3,"EngineAssociation":"5.4"}', encoding="utf-8")
    (package / "Content" / "Fixture.umap").write_bytes(b"synthetic package payload")
    write_jpeg(package / "Cover.jpg")
    before = _sources(root)
    library_id = _library(client, root, "mixed")

    dry_run = _body(client.post(f"/api/libraries/{library_id}/dry-run", json={}))
    assert dry_run["coverage"]["status"] == "complete"
    assert dry_run["total_assets"] == 31
    samples = {item["relative_path"] for item in dry_run["sample_assets"]}
    assert package.name in samples
    assert f"{package.name}/Cover.jpg" not in samples
    assert _files(factory, library_id) == {}
    assert _body(client.get("/api/photos/review"))["items"] == []
    with factory() as db:
        assert db.scalar(select(func.count()).select_from(PhotoLink)) == 0
        assert db.scalar(select(func.count()).select_from(CatalogRelationship)) == 0
    assert _sources(root) == before

    _scan(factory, library_id)
    ids = _files(factory, library_id)
    assert set(ids) == samples
    result = _grouped(client, library_id=library_id, page_size=100)
    assert result["total"] == 28
    assert len(result["items"]) == 28
    assert next(item for item in result["facets"]["libraries"] if item["id"] == library_id)["count"] == 28
    rows = {item["id"]: item for item in result["items"]}
    assert sum(item["original_name"].startswith("Still") for item in rows.values()) == 23
    originals = {ids["Garden.DNG"], ids["Garden.JPG"]}
    grouped_original, = [item for item in rows.values() if item["id"] in originals]
    group = grouped_original["photo_group"]
    assert set(group["matched_member_ids"]) == originals
    assert ids["Garden-Edited.tiff"] in rows
    assert ids["Garden-final.jpg"] in rows
    assert ids["Different capture/Garden.JPG"] in rows
    assert ids["Garden.xmp"] not in rows
    assert ids["Garden-Edited.tiff.xmp"] not in rows
    permitted = {file["id"]: file["role"] for file in group["files"]}
    assert permitted == {
        ids["Garden.DNG"]: "original",
        ids["Garden.JPG"]: "camera_jpeg",
        ids["Garden.xmp"]: "sidecar",
        ids["Garden-Edited.tiff"]: "finished_edit",
    }
    assert _detail(client, ids["Garden-Edited.tiff"])["photo_role"] == "finished_edit"
    assert "photo_group" not in _detail(client, ids["Garden-final.jpg"])
    review, = [item for item in _body(client.get("/api/photos/review"))["items"] if item["group_id"] == group["id"]]
    assert review["file_id"] == ids["Garden-final.jpg"]
    assert "photo_group" not in _detail(client, ids["Different capture/Garden.JPG"])

    unreal = rows[ids[package.name]]
    assert unreal["package_format"] == "uproject"
    assert unreal["ue_versions"] == ["5.4"]
    assert "photo_group" not in unreal
    cover = client.get(unreal["primary_preview_url"])
    assert cover.status_code == 200
    assert cover.headers["content-type"] == "image/webp"
    assert _sources(root) == before


def test_raw_arrival_keeps_file_state_and_group_organization_separate(app_client, tmp_path):
    client, factory, _ = app_client
    _login(client)
    root = tmp_path / "Photo arrival"
    other = tmp_path / "Independent photos"
    root.mkdir()
    other.mkdir()
    write_jpeg(root / "Garden.JPG", orientation=6)
    write_jpeg(other / "Garden.JPEG", orientation=6)
    library_id = _library(client, root)
    other_id = _library(client, other)
    _scan(factory, library_id)
    _scan(factory, other_id)
    jpeg_id = _files(factory, library_id)["Garden.JPG"]
    other_jpeg_id = _files(factory, other_id)["Garden.JPEG"]
    _login(client, "artist")
    assert _body(client.post(f"/api/favorites/{jpeg_id}"))["is_favorite"]
    _body(client.post(f"/api/assets/{jpeg_id}/tags", json={"name": "JPEG notes"}))

    write_bayer_dng(root / "Garden.DNG")
    write_sidecar(root / "Garden.xmp")
    _tiff(root / "Garden-Edited.tiff")
    write_sidecar(root / "Garden-Edited.tiff.xmp")
    before = _sources(root)
    _scan(factory, library_id)
    ids = _files(factory, library_id)
    raw_id = ids["Garden.DNG"]
    edit_id = ids["Garden-Edited.tiff"]
    assert ids["Garden.JPG"] == jpeg_id
    jpeg = _detail(client, jpeg_id)
    assert jpeg["is_favorite"]
    assert {tag["slug"] for tag in jpeg["tags"]} == {"jpeg-notes"}
    group_id = jpeg["photo_group"]["id"]
    assert not jpeg["photo_group"]["is_favorite"]

    assert _body(client.post(f"/api/photos/{group_id}/favorite"))["is_favorite"]
    _body(client.post(f"/api/photos/{group_id}/tags", json={"name": "Shoot selection"}))
    collection = _body(client.post("/api/collections", json={"name": "Selects", "scope": "personal"}), 201)
    collection_id = collection["id"]
    _body(client.put(f"/api/photos/{group_id}/collections/{collection_id}"))
    _body(client.put(f"/api/photos/{group_id}/collections/{collection_id}"))

    for format_query, expected, file in (
        ("raw", raw_id, root / "Garden.DNG"),
        ("jpeg", jpeg_id, root / "Garden.JPG"),
    ):
        result = _grouped(client, library_id=library_id, package_format=format_query, collection_id=collection_id)
        assert result["total"] == 1
        card, = result["items"]
        assert card["id"] == expected
        group = card["photo_group"]
        assert group["id"] == group_id
        assert group["displayed_member_id"] == group["selected_download_id"] == expected
        assert group["matched_member_ids"] == [expected]
        assert group["is_favorite"]
        assert {tag["slug"] for tag in group["tags"]} == {"shoot-selection"}
        assert group["collections"] == [{"id": collection_id, "name": "Selects"}]
        files = {item["id"]: item for item in group["files"]}
        assert files[jpeg_id]["is_favorite"]
        assert not files[raw_id]["is_favorite"]
        assert {tag["slug"] for tag in files[jpeg_id]["tags"]} == {"jpeg-notes"}
        assert files[raw_id]["tags"] == []
        download = client.get(files[expected]["download_url"])
        assert download.status_code == 200
        assert download.content == file.read_bytes()

    # Simulate a RAW decoder that cannot produce a thumbnail while its related JPEG can.
    with factory() as db:
        for preview in db.scalars(select(AssetPreview).where(AssetPreview.asset_id == raw_id)):
            db.delete(preview)
        db.commit()
    raw_card, = _grouped(client, library_id=library_id, package_format="raw")["items"]
    assert raw_card["primary_preview_url"] == jpeg["primary_preview_url"]
    assert raw_card["photo_group"]["selected_download_id"] == raw_id

    assert _grouped(client, library_id=library_id, package_format="raw", tags="jpeg-notes")["total"] == 0
    assert _grouped(client, library_id=library_id, package_format="raw", tags="shoot-selection")["total"] == 1
    assert _grouped(client, library_id=other_id, collection_id=collection_id)["total"] == 0
    assert not _detail(client, edit_id)["is_favorite"]
    assert _detail(client, edit_id)["tags"] == []
    assert not _detail(client, other_jpeg_id)["is_favorite"]
    shared = _body(client.get(f"/api/collections/{collection_id}"))
    assert len(shared["items"]) == 1
    assert shared["items"][0]["photo_group"]["id"] == group_id
    counts = _body(client.get("/api/collections"))["items"]
    assert next(item for item in counts if item["id"] == collection_id)["asset_count"] == 1

    seen = []
    for page in range(1, 4):
        response = _grouped(client, q="Garden", sort="name_asc", page_size=1, page=page)
        assert response["total"] == response["total_pages"] == 3
        row, = response["items"]
        seen.append(row["photo_group"]["id"] if row["id"] in {raw_id, jpeg_id} else row["id"])
    assert set(seen) == {group_id, edit_id, other_jpeg_id}
    assert _grouped(client, q="Garden", library_id=library_id)["total"] == 2
    assert _grouped(client, q="Garden", library_id=other_id)["total"] == 1
    assert _grouped(client, q="Garden", page_size=1, page=4)["items"] == []

    _scan(factory, library_id)
    assert _files(factory, library_id) == ids
    assert _detail(client, jpeg_id)["photo_group"]["id"] == group_id
    assert not _body(client.post(f"/api/photos/{group_id}/favorite"))["is_favorite"]
    assert _detail(client, jpeg_id)["is_favorite"]
    assert _grouped(client, library_id=library_id, favorites_only="true", package_format="raw")["total"] == 0
    assert _grouped(client, library_id=library_id, favorites_only="true", package_format="jpeg")["total"] == 1
    assert _sources(root) == before


@pytest.mark.parametrize("decision", ["accepted", "rejected"])
def test_review_history_survives_rescan_and_changed_evidence_requires_review(app_client, tmp_path, decision):
    client, factory, _ = app_client
    _login(client)
    root = tmp_path / "Photo review"
    root.mkdir()
    write_bayer_dng(root / "Garden.DNG")
    write_jpeg(root / "Garden.JPG")
    write_jpeg(root / "Garden-final.jpg")
    library_id = _library(client, root)
    _scan(factory, library_id)
    ids = _files(factory, library_id)
    edit_id = ids["Garden-final.jpg"]
    review, = _body(client.get("/api/photos/review"))["items"]
    assert review["role"] == "finished_edit"
    assert review["file_id"] == edit_id
    group_id = review["group_id"]
    review_id = review["id"]
    assert edit_id not in _photo_items(client, group_id)
    _login(client, "artist")
    assert client.get("/api/photos/review").status_code == 403
    assert client.post(f"/api/photos/review/{review_id}", json={"decision": decision}).status_code == 403
    _login(client)
    resolved = _body(client.post(f"/api/photos/review/{review_id}", json={"decision": decision}))
    assert resolved == {"id": review_id, "decision": decision}

    for _ in range(2):
        with factory() as db:
            assert reindex_single_asset(db, edit_id)["status"] == "completed"
    assert _files(factory, library_id) == ids
    assert _body(client.get("/api/photos/review"))["items"] == []
    assert (edit_id in _photo_items(client, group_id)) is (decision == "accepted")
    with factory() as db:
        original = db.get(CatalogRelationship, review_id)
        assert original.decision == decision
        assert db.get(User, original.reviewed_by).username == "admin"
        version = original.evidence_revision
        history, = db.scalars(select(AuditLog).where(
            AuditLog.action == "photo_relationship_review", AuditLog.resource_id == review_id,
        )).all()
        assert json.loads(history.details_json)["evidence_revision"] == version

    # An XMP relationship is usually accepted automatically. Prior reviewer decisions
    # need fresh review when the supporting evidence changes.
    write_sidecar(root / "Garden-final.jpg.xmp")
    before = _sources(root)
    _scan(factory, library_id)
    replacement, = _body(client.get("/api/photos/review"))["items"]
    assert replacement["id"] != review_id
    assert replacement["file_id"] == edit_id
    assert replacement["group_id"] == group_id
    assert edit_id not in _photo_items(client, group_id)
    assert client.post(f"/api/photos/review/{review_id}", json={"decision": "accepted"}).status_code in {404, 409}
    with factory() as db:
        assert db.get(CatalogRelationship, review_id).decision == decision
        assert db.get(CatalogRelationship, replacement["id"]).evidence_revision != version
        assert db.get(CatalogRelationship, replacement["id"]).decision == "suggested"
    assert _sources(root) == before


def test_photo_derivatives_are_private_bounded_and_refreshed_by_revision(app_client, tmp_path):
    client, factory, _ = app_client
    _login(client)
    root = tmp_path / "Photo preview"
    root.mkdir()
    jpeg = root / "Garden.JPG"
    raw = root / "Garden.DNG"
    sidecar = root / "Garden.xmp"
    opaque = root / "Opaque.CR3"
    write_jpeg(jpeg, orientation=6, color="red")
    write_bayer_dng(raw)
    write_sidecar(sidecar, lens="50mm")
    opaque.write_bytes(b"unsupported format fixture")
    before = _sources(root)
    library_id = _library(client, root)
    _scan(factory, library_id)
    ids = _files(factory, library_id)
    jpeg_id, raw_id, xmp_id = ids["Garden.JPG"], ids["Garden.DNG"], ids["Garden.xmp"]
    jpeg_detail = _detail(client, jpeg_id)
    meta = jpeg_detail["technical_metadata"]["photography"]
    assert (meta["width"], meta["height"], meta["orientation"], meta["color_space"]) == (60, 40, 6, "sRGB")
    assert (meta["model"], meta["lens"], meta["iso"]) == ("Fixture Camera", "Fixture 50mm", 400)
    assert meta["exposure_seconds"] == pytest.approx(1 / 250)
    assert meta["capture_time"] == "2024-08-05T13:14:15"
    assert meta["capture_timezone"] == "+02:00"
    assert not any("gps" in field.lower() for field in meta)
    assert not any("gps" in field.lower() for field in meta["provenance"])
    assert _detail(client, xmp_id)["technical_metadata"]["photography"]["lens"] == "50mm"
    unavailable = _detail(client, ids["Opaque.CR3"])
    assert unavailable["capabilities"]["preview"] == "decoder_unavailable"
    assert unavailable["primary_preview_url"] is None
    assert unavailable["previews"] == []

    raw_detail = _detail(client, raw_id)
    rmeta = raw_detail["technical_metadata"]["photography"]
    assert (rmeta["width"], rmeta["height"], rmeta["preview_origin"]) == (16, 12, "embedded")
    raw_image = client.get(raw_detail["primary_preview_url"])
    assert raw_image.status_code == 200
    with Image.open(io.BytesIO(raw_image.content)) as image:
        assert image.format == "WEBP"
        assert image.size == (6, 8)
        assert not image.getexif()

    url = jpeg_detail["primary_preview_url"]
    derivative = client.get(url)
    assert derivative.status_code == 200
    assert derivative.headers["content-type"] == "image/webp"
    with Image.open(io.BytesIO(derivative.content)) as image:
        assert image.size == (40, 60)
        assert not image.getexif()
        assert "xmp" not in image.info
        assert "icc_profile" not in image.info
    with factory() as db:
        artist = db.scalar(select(User).where(User.username == "artist"))
        token, _ = create_api_token(db, artist, name="fixture preview only", scopes=["preview"])
        revision = db.get(CatalogOccurrence, xmp_id).source_revision
    preview_only = {"Authorization": f"Bearer {token}"}
    assert client.get(url, headers=preview_only).content == derivative.content
    assert client.get(f"/api/downloads/assets/{jpeg_id}", headers=preview_only).status_code == 403
    download = client.get(f"/api/downloads/assets/{jpeg_id}")
    assert download.status_code == 200
    assert download.content == before["Garden.JPG"][1]
    assert _sources(root) == before

    write_sidecar(sidecar, lens="70mm")
    updated_sources = _sources(root)
    with factory() as db:
        assert reindex_single_asset(db, xmp_id)["status"] == "completed"
    assert _files(factory, library_id) == ids
    assert _sources(root) == updated_sources
    with factory() as db:
        assert db.get(CatalogOccurrence, xmp_id).source_revision != revision
    new_sidecar = _detail(client, xmp_id)["technical_metadata"]["photography"]
    assert new_sidecar["lens"] == "70mm"
    assert new_sidecar["provenance"]["lens"]["source"] == "XMP sidecar"
    assert client.get(url).content == derivative.content

    original_stat = jpeg.stat()
    write_jpeg(jpeg, orientation=6, color="blue")
    os.utime(jpeg, ns=(original_stat.st_atime_ns, original_stat.st_mtime_ns))
    updated_sources = _sources(root)
    _scan(factory, library_id)
    assert _files(factory, library_id) == ids
    updated = _detail(client, jpeg_id)
    refreshed_url = updated["primary_preview_url"]
    refreshed = client.get(refreshed_url, headers=preview_only)
    assert refreshed.status_code == 200
    assert refreshed.content != derivative.content
    assert refreshed.content != updated_sources["Garden.JPG"][1]

    with factory() as db:
        asset = db.get(Asset, jpeg_id)
        preview, = asset.previews
        cache = get_settings().thumbnails_dir / preview.cached_filename
        assert cache.is_file()
        cache.unlink()
        # A missing derivative must never expose even a pre-existing fallback.
        preview.source_relative_path = jpeg.name
        preview.remote_url = "https://preview.invalid/source.jpg"
        db.commit()
    for headers in (preview_only, {}):
        missing = client.get(refreshed_url, headers=headers, follow_redirects=False)
        assert missing.status_code == 404
        assert "location" not in missing.headers
        assert missing.content != updated_sources["Garden.JPG"][1]
    assert _sources(root) == updated_sources
