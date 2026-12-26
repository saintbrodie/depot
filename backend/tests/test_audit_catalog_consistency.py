"""Post-consolidation catalog consistency regressions."""

import json

import pytest
from PIL import Image
from sqlalchemy import select

from app.models import Asset, AssetVersion
from app.models.asset import AssetLink
from app.models.catalog import CatalogOccurrence
from test_audit_delivery_guards import login, scan_fixture
from test_photography_handler import write_bayer_dng, write_jpeg


def make_pack(root):
    pack = root / "Alpine Collection"
    pack.mkdir(parents=True)
    (pack / "Peak.mov").write_bytes(bytes.fromhex("000000186674797071742020") + bytes(32))
    manifest = pack / "product.json"
    manifest.write_text(json.dumps({
        "product_id": "alpine-01", "publisher": "PeakCinema", "description": "Local mountain footage",
    }), encoding="utf-8")
    return manifest


def test_f8_automatic_root_preserves_unreal_inventory_and_delegated_leftovers(app_client, tmp_path):
    client, factory, root = app_client
    _, dedicated_ids = scan_fixture(factory, root, "unreal")
    _, mixed_ids = scan_fixture(factory, root)
    assert set(mixed_ids) == set(dedicated_ids)
    with factory() as db:
        for ids in (dedicated_ids, mixed_ids):
            assert len(ids) == 9
            assert len(db.scalars(select(AssetVersion).where(AssetVersion.asset_id.in_(ids.values()))).all()) == 11
            assert len(db.scalars(select(AssetLink).where(AssetLink.asset_id.in_(ids.values()))).all()) == 6
    sibling = tmp_path / "Mixed"
    extras = sibling / "Unreal" / "Extras"
    extras.mkdir(parents=True)
    Image.new("RGB", (16, 16), "blue").save(extras / "Logo.png")
    (extras / "Guide.pdf").write_bytes(b"%PDF-1.4")
    _, nested_ids = scan_fixture(factory, sibling)
    assert "Unreal/Extras/Logo.png" in nested_ids
    assert "Unreal/Extras/Guide.pdf" in nested_ids


def test_f9_edit_wins_and_removed_manifest_value_retires(app_client, tmp_path):
    client, factory, _ = app_client
    root = tmp_path / "Footage"
    manifest = make_pack(root)
    lib, ids = scan_fixture(factory, root)
    login(client)
    pack = ids["Alpine Collection"]
    assert client.get("/api/assets", params={"library_id": lib, "q": "alpine-01"}).json()["total"] == 1
    assert client.patch(f"/api/assets/{pack}", json={
        "description": "Human editorial choice", "title": "Editorial title", "ue_versions": ["5.4"],
    }).status_code == 200
    manifest.write_text(json.dumps({
        "product_id": "alpine-01", "description": "Local replacement description",
    }), encoding="utf-8")
    scan_fixture(factory, root, library_id=lib)
    detail = client.get(f"/api/items/{pack}").json()
    assert detail["description"] == "Human editorial choice"
    assert detail["provenance"]["description"]["provenance"] == "manual"
    assert detail["original_publisher"] is None
    asset = client.get(f"/api/assets/{pack}").json()
    assert asset["description"] == detail["description"]
    assert "manual_override_baseline" not in asset["technical_metadata"]
    assert asset["title"] == detail["title"] == "Editorial title"
    assert asset["slug"] == "editorial-title"
    assert asset["ue_versions"] == ["5.4"]
    assert client.get("/api/assets", params={"library_id": lib, "q": "PeakCinema"}).json()["total"] == 0
    assert client.patch(f"/api/assets/{pack}", json={
        "description": "Conflicting edit", "clear_overrides": ["description"],
    }).status_code == 422
    restored = client.patch(f"/api/assets/{pack}", json={"clear_overrides": ["description"]})
    assert restored.status_code == 200
    assert restored.json()["description"] == "Local replacement description"
    assert restored.json()["title"] == "Editorial title"
    assert "description" not in restored.json()["manual_override_fields"]
    again = client.get(f"/api/items/{pack}").json()
    assert again["description"] == restored.json()["description"]
    assert again["provenance"]["description"]["provenance"] == "local_fact"
    assert client.get("/api/assets", params={"library_id": lib, "q": "replacement"}).json()["total"] == 1


@pytest.mark.parametrize("library_type", ["unreal", "automatic"])
def test_f9_removed_local_shortcut_leaves_history_and_recovers_same_id(app_client, library_type):
    client, factory, root = app_client
    login(client)
    lib, ids = scan_fixture(factory, root, library_type)
    shortcut, = root.rglob("Dragon IK Plugin _ Fab.url")
    product_id = ids[shortcut.parent.relative_to(root).as_posix()]
    original = shortcut.read_bytes()
    asset_route = f"/api/assets/{product_id}"
    item_route = f"/api/items/{product_id}"
    link, = client.get(asset_route).json()["links"]
    source, = client.get(item_route).json()["sources"]
    shortcut.unlink()
    scan_fixture(factory, root, library_type, library_id=lib)
    assert client.get(asset_route).json()["links"] == []
    historical, = client.get(item_route).json()["sources"]
    assert historical["source_id"] == source["source_id"]
    assert historical["association_state"] == "stale"
    linked = client.get("/api/assets", params={"library_id": lib, "has_link": True}).json()["items"]
    assert product_id not in {item["id"] for item in linked}
    shortcut.write_bytes(original)
    scan_fixture(factory, root, library_type, library_id=lib)
    restored, = client.get(asset_route).json()["links"]
    assert restored["id"] == link["id"]
    assert client.get(item_route).json()["sources"][0]["association_state"] == source["association_state"]


def test_f10_packs_and_saved_mode_survive_unrelated_photo_group(app_client, tmp_path):
    client, factory, _ = app_client
    root = tmp_path / "Footage"
    make_pack(root)
    lib, ids = scan_fixture(factory, root)
    login(client)
    pack = ids["Alpine Collection"]
    params = {"library_id": lib, "q": "Peak.mov", "result_mode": "packs", "group_photos": True}
    assert [x["id"] for x in client.get("/api/assets", params=params).json()["items"]] == [pack]
    photo_root = tmp_path / "Photos"
    photo_root.mkdir()
    write_jpeg(photo_root / "Pair.JPG")
    write_bayer_dng(photo_root / "Pair.DNG")
    scan_fixture(factory, photo_root, "photography")
    result = client.get("/api/assets", params=params).json()
    assert [x["id"] for x in result["items"]] == [pack]
    assert next(x["count"] for x in result["facets"]["libraries"] if x["id"] == lib) == 1
    assert result["facets"]["formats"] == [{"value": result["items"][0]["package_format"], "count": 1}]
    combined = client.get("/api/assets", params={**params, "result_mode": "combined", "facet_scope": "results"}).json()
    combined_count = next(entry["count"] for entry in combined["facets"]["libraries"] if entry["id"] == lib)
    assert combined_count == combined["total"]
    assert sum(entry["count"] for entry in combined["facets"]["formats"]) == combined_count
    saved = client.post("/api/smart-collections", json={
        "name": "Footage packs", "scope": "personal",
        "definition": {"library_id": lib, "q": "Peak.mov", "result_mode": "packs"},
    })
    assert saved.status_code == 201
    assert saved.json()["definition"]["result_mode"] == "packs"
    reopened = client.get(f"/api/smart-collections/{saved.json()['id']}").json()
    assert [x["id"] for x in reopened["items"]] == [pack]


def test_f7_f15_saved_sequence_cover_and_current_decision_survive_rescan(app_client, tmp_path):
    client, factory, _ = app_client
    root = tmp_path / "Renders"
    root.mkdir()
    for number in range(1, 9):
        Image.new("RGB", (16, 16), (number * 20, 10, 20)).save(root / f"Glow_{number:04}.png")
    lib, _ = scan_fixture(factory, root)
    login(client)
    params = {"q": "Glow", "library_id": lib, "result_mode": "packs"}
    results = client.get("/api/assets", params=params).json()
    assert results["total"] == 1
    item = results["items"][0]["id"]
    assert results["items"][0]["virtual_item"]
    assert results["items"][0]["primary_preview_url"]
    assert client.get("/api/assets", params={**params, "result_mode": "combined"}).json()["total"] == 1
    files = client.get("/api/assets", params={**params, "result_mode": "files"}).json()
    assert files["total"] == 8
    assert all(not entry.get("virtual_item") for entry in files["items"])
    route = f"/api/items/{item}"
    context = client.post("/api/search/context", json={
        "query": "Glow", "library_id": lib, "result_mode": "packs", "mode": "keyword",
    }).json()
    assert context["total_matches"] == 1
    candidate, = context["candidates"]
    assert candidate["id"] == item and candidate["actions"]["detail_url"] == route
    detail = client.get(route).json()
    assert detail["gallery"]
    assert client.get(detail["gallery"][0]["url"]).status_code == 200
    col = client.post("/api/collections", json={"name": "Hero renders", "scope": "personal"}).json()["id"]
    assert client.post(f"/api/collections/{col}/assets", json={"asset_id": item}).status_code == 200
    assert client.post(f"{route}/favorite").json()["is_favorite"]
    assert [row["id"] for row in client.get("/api/assets", params={
        **params, "favorites_only": True,
    }).json()["items"]] == [item]
    saved = client.post("/api/smart-collections", json={
        "name": "Sequence query", "scope": "personal", "definition": params,
    }).json()
    assert [row["id"] for row in client.get(f"/api/smart-collections/{saved['id']}").json()["items"]] == [item]
    split = client.post(f"{route}/decisions", json={"action": "show_separately"}).json()["decision_id"]
    scan_fixture(factory, root, library_id=lib)
    assert client.get(route).json()["grouping"]["decision_id"] == split
    assert client.get(route).json()["contents"]["members"] == []
    assert client.get("/api/assets", params=params).json()["total"] == 0
    assert client.get(f"/api/collections/{col}").json()["items"][0]["id"] == item
    assert client.get("/api/favorites").json()["items"][0]["id"] == item
    assert client.post(f"{route}/decisions/{split}/undo").status_code == 200
    assert client.post(f"{route}/decisions/{split}/undo").status_code == 404
    scan_fixture(factory, root, library_id=lib)
    assert len(client.get(route).json()["contents"]["members"]) == 8
    with factory() as db:
        frames = db.scalars(select(CatalogOccurrence).join(
            Asset, Asset.id == CatalogOccurrence.container_asset_id,
        ).where(Asset.library_id == lib))
        for frame in frames:
            frame.allowed_operations_json = "[]"
        db.commit()
    assert client.get("/api/assets", params=params).json()["total"] == 0
