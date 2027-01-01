"""User-confirmed public references and reviewed asset metadata."""

from sqlalchemy import select

from app.models import Asset, Library
from app.models.catalog import CatalogOccurrence
from app.services.indexer import scan_library


def test_confirm_web_source_keeps_provenance_and_indexes_chosen_description(app_client):
    client, factory, _ = app_client
    with factory() as db:
        library = db.scalar(select(Library))
        assert scan_library(db, library.id)["status"] == "completed"
        asset = db.scalar(select(Asset).where(Asset.title.contains("Dragon")))
        asset_id = asset.id
        previous_description = asset.description

    base = f"/api/assets/{asset_id}"
    endpoint = base + "/web-sources"
    item_url = f"/api/items/{asset_id}"
    url = "https://www.turbosquid.com/3d-models/dragon-rig-example?utm_source=example"
    summary = "Quillforest stunt rig with wing poses and alternate materials."
    assert client.post("/api/auth/login", json={"username": "artist", "password": "artist-pass-123"}).status_code == 200
    assert client.post(endpoint, json={"url": url, "summary": summary}).status_code == 403
    assert client.post("/api/auth/login", json={"username": "admin", "password": "test-admin-pass-123"}).status_code == 200

    for invalid in ("https://127.0.0.1/item", "https://person:secret@example.com/item", "https://example.com/item?token=secret"):
        assert client.post(endpoint, json={"url": invalid}).status_code == 422
    assert client.post(endpoint, json={"url": url, "use_as_description": True}).status_code == 422

    created = client.post(endpoint, json={"url": url, "summary": summary})
    assert created.status_code == 201, created.text
    source_id = created.json()["source_id"]
    assert created.json()["description_applied"] is False
    assert client.get(base).json()["description"] == previous_description

    source = next(s for s in client.get(item_url).json()["sources"] if s["source_id"] == source_id)
    assert source["canonical_url"] == "https://www.turbosquid.com/3d-models/dragon-rig-example"
    assert source["provider_key"] == "turbosquid"
    assert source["association_state"] == "confirmed"
    assert source["fetch_status"] == "disabled"
    assert source["summary"] == summary
    assert source["asset_link_id"] is None

    applied = client.post(endpoint, json={"url": source["canonical_url"], "summary": summary, "use_as_description": True})
    assert applied.status_code == 201, applied.text
    assert applied.json() == {"source_id": source_id, "description_applied": True}
    detail = client.get(base).json()
    assert detail["description"] == summary
    assert client.get(item_url).json()["description"] == summary
    assert any(item["id"] == asset_id for item in client.get("/api/assets", params={"q": "Quillforest"}).json()["items"])
    assert all(link["normalized_url"] != source["canonical_url"] for link in detail["links"])

    reset = client.patch(base, json={"clear_overrides": ["description"]})
    assert reset.status_code == 200, reset.text
    assert reset.json()["description"] == previous_description
    assert any(s["source_id"] == source_id and s["summary"] == summary for s in client.get(item_url).json()["sources"])

    with factory() as db:
        occurrence = db.scalar(select(CatalogOccurrence).where(
            CatalogOccurrence.container_asset_id == asset_id, CatalogOccurrence.member_key == "",
        ))
        occurrence.allowed_operations_json = "[]"
        db.commit()
    assert client.post(endpoint, json={"url": url}).status_code == 404
