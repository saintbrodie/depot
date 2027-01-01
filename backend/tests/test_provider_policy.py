"""Exercise external browser disclosure without making any network requests."""

from urllib.parse import parse_qs, urlsplit

import httpx

from app.models.catalog import CatalogOccurrence
from test_automatic_catalog import _create, _login
from test_product_matching import listing, motion_pack, scan_items


def test_reviewed_browser_payload_and_live_rights(app_client, tmp_path, monkeypatch):
    client, factory, _ = app_client
    def deny_network(*args, **kwargs):
        raise AssertionError("External HTTP transport called during offline review")

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", deny_network)
    root = tmp_path / "providers"
    motion_pack(root, "Offline", shortcut=0)
    _login(client)
    library_id = _create(client, root)
    item_id = scan_items(factory, library_id)["Offline"]
    for path in ("/api/assets", f"/api/items/{item_id}", "/api/enrichment/review"):
        assert client.get(path).is_success
    providers = client.get("/api/enrichment/providers").json()["providers"]
    assert providers and all(row["status"] == "disabled" and row["operations"] == [] for row in providers)
    for sensitive in ("Studio C:\\Secrets\\pack", "Build https://example.com/private", "token: secret", "foo=bar"):
        response = client.post("/api/enrichment/preview", json={"item_id": item_id, "terms": sensitive})
        assert response.status_code == 422, response.text
    reviewed = client.post("/api/enrichment/preview", json={
        "item_id": item_id, "terms": "  Offline   Motion  ", "site": "fab", "kind": "images",
    }).json()
    assert reviewed["payload"] == "Offline Motion site:fab.com" and reviewed["item_ids"] == [item_id]
    outbound = client.get(reviewed["browser_url"], follow_redirects=False)
    assert outbound.status_code == 307
    target = urlsplit(outbound.headers["Location"])
    assert (target.hostname, target.path) == ("search.brave.com", "/images")
    assert parse_qs(target.query) == {"q": [reviewed["payload"]]}
    assert outbound.headers["Referrer-Policy"] == "no-referrer"
    assert client.get(reviewed["browser_url"] + "x", follow_redirects=False).status_code == 409
    with factory() as db:
        db.get(CatalogOccurrence, item_id).license_status = "restricted"
        db.commit()
    assert client.get(reviewed["browser_url"], follow_redirects=False).status_code == 403
    assert client.post("/api/enrichment/preview", json={"item_id": item_id, "terms": "Offline"}).status_code == 403
    assert client.post(f"/api/assets/{item_id}/web-sources", json={"url": listing(1)}).status_code == 201
