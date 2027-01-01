"""Creative Library product experience with disposable source and catalog data."""

from io import BytesIO

from PIL import Image
from sqlalchemy import select

from app.config import get_settings
from app.core.security import create_api_token
from app.models import Asset, User
from app.services.indexer import scan_library
from creative_fixtures import blank_font
from test_automatic_catalog import _create, _login, _snapshot
from test_creative_groups import _group_fixture, _groups, _write


def test_pixel_filter_and_edited_description_use_current_item_metadata(app_client, tmp_path):
    client, factory, _ = app_client
    root = tmp_path / "Creative"
    _group_fixture(root)
    sources = _snapshot(root)
    _login(client)
    library_id = _create(client, root)
    with factory() as db:
        scan_library(db, library_id, compute_dir_sizes=False)
    variant = _groups(factory, library_id)["variant", "Graphics/Kit A/beacon"]
    response = client.get("/api/assets", params={"library_id": library_id, "q": "Beacon 512 px raster"})
    assert response.is_success
    result = response.json()
    assert result["total"] == 1 and result["items"][0]["original_name"] == "Beacon.png"
    assert "512x512" in result["items"][0]["display_path"]
    assert not result["items"][0].get("virtual_item")
    assert client.patch(f"/api/items/{variant}/metadata", json={"description": "Generated orchard artwork"}).is_success
    with factory() as db:
        scan_library(db, library_id, compute_dir_sizes=False)
    detail = client.get(f"/api/items/{variant}").json()
    assert detail["description"] == "Generated orchard artwork"
    assert detail["provenance"]["description"]["provenance"] == "manual"
    result = client.get("/api/assets", params={"library_id": library_id, "q": "orchard", "result_mode": "packs"}).json()
    assert variant in {item["id"] for item in result["items"]}
    assert _snapshot(root) == sources


def test_font_specimen_honors_preview_rights_and_decoder_state(app_client, tmp_path, monkeypatch):
    client, factory, _ = app_client
    root = tmp_path / "Creative"
    _write(root, "Specimen.ttf", blank_font())
    sources = _snapshot(root)
    _login(client)
    library_id = _create(client, root)
    with factory() as db:
        scan_library(db, library_id, compute_dir_sizes=False)
        asset_id = db.scalar(select(Asset.id).where(Asset.library_id == library_id))
        user = db.scalar(select(User).where(User.username == "artist"))
        search_only, _ = create_api_token(db, user, "specimen search", ["search"])
        preview, _ = create_api_token(db, user, "specimen preview", ["search", "preview"])
    url = f"/api/media/font-samples/{asset_id}"
    assert client.post(url, json={"text": "Generated"}, headers={"Authorization": f"Bearer {search_only}"}).status_code == 403
    sample = client.post(url, json={"text": "Generated"}, headers={"Authorization": f"Bearer {preview}"})
    assert sample.headers["content-type"] == "image/webp"
    with Image.open(BytesIO(sample.content)) as image:
        assert image.format == "WEBP"
    monkeypatch.setenv("DEPOT_OPTIONAL_DECODERS_ENABLED", "false")
    get_settings.cache_clear()
    try:
        assert client.post(url, json={"text": "Generated"}).status_code == 422
    finally:
        get_settings.cache_clear()
    assert _snapshot(root) == sources


def test_track_list_review_apply_and_undo_keep_original_names(app_client, tmp_path):
    client, factory, _ = app_client
    root = tmp_path / "Creative"
    for relative in ("Sound/Disc 01/01.wav", "Sound/Disc 01/02.wav", "Other/Disc 01/01.wav"):
        _write(root, relative, b"RIFF\0\0\0\0WAVE")
    original = _snapshot(root)
    _login(client)
    library_id = _create(client, root)
    with factory() as db:
        scan_library(db, library_id, compute_dir_sizes=False)
    body = {
        "library_id": library_id, "folder": "Sound",
        "text": "disc,track,title\n1,1,Generated Chime\n1,2,Duplicate A\n1,2,Duplicate B\n1,3,Missing",
    }
    result = client.post("/api/assets/track-list/preview", json=body)
    assert result.is_success, result.text
    review = result.json()
    track = review["matches"][0]
    assert len(review["matches"]) == 1 and track["original_name"] == "01.wav"
    assert {row["status"] for row in review["unresolved"]} == {"missing", "ambiguous"}
    expected = {**body, "revision": review["revision"], "selected_asset_ids": [track["asset_id"]]}
    applied = client.post("/api/assets/track-list/apply", json=expected)
    assert applied.is_success, applied.text
    assert client.post("/api/assets/track-list/apply", json=expected).status_code == 409
    assert client.get(f"/api/assets/{track['asset_id']}").json()["title"] == "Generated Chime"
    for query in ("Generated Chime", "01.wav"):
        items = client.get("/api/assets", params={"library_id": library_id, "q": query}).json()["items"]
        assert track["asset_id"] in {item["id"] for item in items}
    batch = applied.json()["batch_id"]
    assert client.post(f"/api/assets/bulk/{batch}/undo").is_success
    assert client.get(f"/api/assets/{track['asset_id']}").json()["title"] == track["current_title"]
    assert _snapshot(root) == original
