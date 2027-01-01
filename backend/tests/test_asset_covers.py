"""Cover changes preserve source files, existing previews, and preview authorization."""

import io
import zipfile

from PIL import Image
from sqlalchemy import select

from app.models import Asset, Library
from app.models.catalog import CatalogOccurrence
from app.services.covers import cache_cover_artwork
from app.services.indexer import scan_library


def _png(size, color):
    output = io.BytesIO()
    Image.new("RGB", size, color).save(output, "PNG")
    return output.getvalue()


def test_discover_select_upload_and_reset_asset_cover(app_client):
    client, factory, source = app_client
    archive = next((source / "Vigilante" / "West").glob("*.zip"))
    with zipfile.ZipFile(archive, "a") as contents:
        contents.writestr("Pack/Screenshots/showcase.png", _png((1200, 750), "navy"))
        contents.writestr("Pack/Textures/cover.png", _png((1600, 1000), "red"))
        contents.writestr("Pack/preview.png", _png((256, 256), "black"))
    original_zip = archive.read_bytes()
    with factory() as db:
        library = db.scalar(select(Library))
        assert scan_library(db, library.id)["status"] == "completed"
        asset = db.scalar(select(Asset).where(Asset.relative_path.endswith(archive.name)))
        asset_id = asset.id
        automatic = cache_cover_artwork(asset, _png((256, 256), "teal"), origin="uasset_render")
        automatic.is_primary = True
        db.add(automatic)
        db.commit()
        auto_url = f"/api/media/thumbnails/{automatic.id}"

    base = f"/api/assets/{asset_id}"
    cover_url = base + "/cover"
    assert client.post("/api/auth/login", json={"username": "artist", "password": "artist-pass-123"}).status_code == 200
    assert client.post(cover_url + "/discover").status_code == 403
    assert client.put(cover_url, json={"preview_id": None}).status_code == 403
    assert client.post("/api/auth/login", json={"username": "admin", "password": "test-admin-pass-123"}).status_code == 200

    found = client.post(cover_url + "/discover")
    assert found.status_code == 200, found.text
    assert found.json()["primary_preview_url"] == auto_url
    artwork = next(preview for preview in found.json()["previews"] if preview["origin"] == "zip_artwork")
    assert (artwork["width"], artwork["height"]) == (1200, 750)
    repeated = client.post(cover_url + "/discover").json()["previews"]
    assert [p["id"] for p in repeated if p["origin"] == "zip_artwork"] == [artwork["id"]]

    selected = client.put(cover_url, json={"preview_id": artwork["id"]})
    assert selected.status_code == 200, selected.text
    assert selected.json()["previews"][0]["id"] == artwork["id"]
    assert client.get(base).json()["primary_preview_url"] == artwork["url"]
    listed = next(item for item in client.get("/api/assets").json()["items"] if item["id"] == asset_id)
    assert listed["primary_preview_url"] == artwork["url"]
    assert client.get(f"/api/items/{asset_id}").json()["gallery"][0]["id"] == artwork["id"]

    invalid = client.post(cover_url, files={"file": ("bad.png", b"not an image", "image/png")})
    assert invalid.status_code == 422
    uploaded = client.post(cover_url, files={"file": ("cover.png", _png((1700, 850), "olive"), "image/png")})
    assert uploaded.status_code == 201, uploaded.text
    uploaded_preview = uploaded.json()["previews"][0]
    assert (uploaded_preview["origin"], uploaded_preview["width"], uploaded_preview["height"]) == ("uploaded_cover", 1600, 800)
    assert client.get(uploaded_preview["url"]).headers["content-type"] == "image/webp"

    reset = client.put(cover_url, json={"preview_id": None}).json()
    assert reset["cover_preview_id"] is None
    assert reset["primary_preview_url"] == auto_url
    assert any(p["id"] == uploaded_preview["id"] for p in reset["previews"])

    assert client.put(cover_url, json={"preview_id": artwork["id"]}).status_code == 200
    with factory() as db:
        occurrence = db.scalar(select(CatalogOccurrence).where(CatalogOccurrence.container_asset_id == asset_id))
        db.add(CatalogOccurrence(
            id="restricted-artwork-member", item_id=occurrence.item_id, container_asset_id=asset_id,
            member_key="Pack/Screenshots/showcase.png", source_revision="fixture", allowed_operations_json="[]",
        ))
        db.commit()
    assert client.get(artwork["url"]).status_code == 404
    assert client.get(base).json()["primary_preview_url"] == auto_url
    assert client.put(cover_url, json={"preview_id": artwork["id"]}).status_code == 404
    assert archive.read_bytes() == original_zip
