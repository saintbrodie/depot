"""Generated products exercise offline source evidence and reversible review."""

import json
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

from sqlalchemy import event, select

from app.models import Asset, AssetPreview
from app.models.catalog import CatalogDecision, CatalogItem, CatalogOccurrence, CatalogProductField, CatalogProductSource
from app.services.indexer import scan_library
from test_automatic_catalog import _create, _login
from test_creative_groups import _group_fixture


IDS = [f"00000000-1234-4567-8910-{index:012d}" for index in range(1, 9)]


def listing(index):
    return f"https://www.fab.com/listings/{IDS[index]}"


def motion_pack(root, name, manifests=(), shortcut=None, document=None):
    folder = root / name
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "Project.prproj").write_bytes(
        b'<PremiereData Version="3"><Project Version="1" ObjectID="1"/></PremiereData>'
    )
    (folder / "(Files)").mkdir(exist_ok=True)
    (folder / "(Files)" / "placeholder.wav").write_bytes(b"RIFF\0\0\0\0WAVE")
    for filename, index, edition, publisher in manifests:
        (folder / filename).write_text(json.dumps({
            "source": {
                "url": listing(index) + "?utm_source=fixture", "provider": "fab", "product_id": IDS[index],
                "application": "adobe-premiere-pro", "edition": edition, "title": "Shared Motion Title",
                "publisher": publisher, "description": "Quillfixture reviewed description",
            },
        }), encoding="utf-8")
    if shortcut is not None:
        (folder / "Reference.url").write_text(f"[InternetShortcut]\nURL={listing(shortcut)}\n", encoding="utf-8")
    if document is not None:
        (folder / "README.md").write_text(f"# Source\nReference {listing(document)}", encoding="utf-8")
    return folder


def scan_items(factory, library_id):
    with factory() as db:
        result = scan_library(db, library_id, compute_dir_sizes=False)
        assert result["status"] == "completed", result
        return dict(db.execute(select(Asset.relative_path, Asset.id).where(Asset.library_id == library_id)).all())


def review(client, item_id):
    response = client.get(f"/api/enrichment/review/{item_id}")
    assert response.is_success, response.text
    return response.json()


def action(client, item_id, candidate, choice, fields=(), replace=None, status=200):
    response = client.post(f"/api/items/{item_id}/source-decisions", json={
        "source_id": candidate["id"], "expected_revision": candidate["revision"], "action": choice,
        "selected_fields": fields, "replace_source_id": replace,
    })
    assert response.status_code == status, response.text
    return response.json()


def test_labeled_offline_matches_abstain_on_shortcuts_titles_tokens_and_conflicts(app_client, tmp_path):
    client, factory, _ = app_client
    root = tmp_path / "source-matches"
    motion_pack(root, "Verified", [("product.json", 0, "Standard", "Publisher A")])
    motion_pack(root, "Same title", [("product.json", 1, "Standard", "Publisher B")])
    motion_pack(root, "Conflict", [("product.json", 2, "Standard", "Publisher A"),
                                   ("manifest.json", 2, "Extended", "Publisher A")])
    motion_pack(root, "Digital-glitch-transitions-EXAMPLE")
    motion_pack(root, "Shortcut", shortcut=3)
    motion_pack(root, "Document", document=4)
    _login(client)
    library_id = _create(client, root)
    ids = scan_items(factory, library_id)
    labeled = {
        name: [(row["state"], row["external_id"]) for row in review(client, ids[name])["candidates"]]
        for name in ("Verified", "Same title", "Conflict", "Digital-glitch-transitions-EXAMPLE", "Shortcut", "Document")
    }
    assert labeled == {
        "Verified": [("verified_local", IDS[0])], "Same title": [("verified_local", IDS[1])],
        "Conflict": [("conflict", IDS[2])], "Digital-glitch-transitions-EXAMPLE": [],
        "Shortcut": [("suggested", IDS[3])], "Document": [("suggested", IDS[4])],
    }
    result = client.get("/api/enrichment/review", params={"library_id": library_id, "reason": "conflict"})
    assert result.is_success and [row["item_id"] for row in result.json()["items"]] == [ids["Conflict"]]
    assert result.json()["currency"] == "unknown"
    verified = review(client, ids["Verified"])["candidates"][0]
    assert verified["url"] == listing(0) and verified["fetch_status"] == "disabled"


def test_review_reason_pages_skip_unmatched_and_denied_rows_with_bounded_queries(app_client, tmp_path):
    client, factory, _ = app_client
    root = tmp_path / "sparse-review"
    root.mkdir()
    _login(client)
    library_id = _create(client, root)
    states = ("conflict", "stale", "suggested")
    ids = [f"audit-item-{index:04d}" for index in range(268)]
    with factory() as db:
        db.add_all(Asset(id=aid, library_id=library_id, relative_path=f"{aid}.txt", slug=aid, title=aid,
                         original_name=f"{aid}.txt", package_format="txt", publisher="Fixture") for aid in ids)
        db.flush()
        db.add_all(CatalogItem(id=aid, library_id=library_id, asset_id=aid, kind="document", format="txt",
                               handler_id="automatic", handler_revision="1") for aid in ids)
        db.flush()
        db.add_all(CatalogOccurrence(
            id=aid, item_id=aid, container_asset_id=aid, source_revision="1", license_status="known",
            allowed_operations_json='["preview"]' if aid == ids[0] else None,
        ) for aid in ids)
        db.add_all(AssetPreview(asset_id=aid, cached_filename="synthetic.webp") for aid in ids if aid != ids[-1])
        candidates = [(ids[0], "conflict"), *((aid, states[index % 3]) for index, aid in enumerate(ids[-6:]))]
        db.add_all(CatalogProductSource(source_id=aid, item_id=aid, provider_key="fab", canonical_url=listing(0),
                                        association_state=state) for aid, state in candidates)
        db.add(CatalogProductSource(source_id="private-url", item_id=ids[1], provider_key="fab",
                                    canonical_url="http://fixture.internal/", association_state="suggested"))
        db.add(CatalogProductField(item_id=ids[-1], source_id=ids[-1], field_name="description",
                                   value_json='"Synthetic proposed field"', revision="candidate", status="superseded"))
        db.add(CatalogProductField(item_id=ids[-1], source_id="manual", field_name="publisher",
                                   value_json='""', provenance="manual"))
        db.commit()

    engine = factory.kw["bind"]
    statements = []

    def count(_connection, _cursor, statement, _parameters, _context, _many):
        statements.append(statement)

    def request(reason, limit, after=None):
        statements.clear()
        params = {"library_id": library_id, "reason": reason, "limit": limit}
        if after:
            params["after"] = after
        response = client.get("/api/enrichment/review", params=params)
        assert response.is_success, response.text
        assert len(statements) <= 14, statements
        return response.json()

    event.listen(engine, "before_cursor_execute", count)
    try:
        for index, reason in enumerate(states):
            expected = ids[-6 + index], ids[-3 + index]
            first = request(reason, 1)
            assert [item["item_id"] for item in first["items"]] == [expected[0]]
            assert first["next"] == expected[0]
            second = request(reason, 1, first["next"])
            assert [item["item_id"] for item in second["items"]] == [expected[1]]
            assert second["next"] is None
        assert len(request("all", 50)["items"]) == 50
        for reason in ("missing_preview", "missing_publisher"):
            result = request(reason, 20)
            assert result["next"] is None
            assert [row["item_id"] for row in result["items"]] == [ids[-1]]
            assert result["items"][0]["candidates"][0]["fields"][0]["proposed"] == "Synthetic proposed field"
    finally:
        event.remove(engine, "before_cursor_execute", count)


def test_review_reject_rescan_replace_lock_unlink_undo_and_search(app_client, tmp_path):
    client, factory, _ = app_client
    root = tmp_path / "source-decisions"
    folder = motion_pack(root, "Review", [("product.json", 0, "Standard", "Sample publisher")], document=1)
    _group_fixture(root)
    _login(client)
    library_id = _create(client, root)
    item_id = scan_items(factory, library_id)["Review"]

    def candidates():
        return {row["external_id"]: row for row in review(client, item_id)["candidates"]}

    old = candidates()[IDS[1]]
    action(client, item_id, old, "reject")
    action(client, item_id, old, "confirm", status=409)
    scan_items(factory, library_id)
    assert candidates()[IDS[1]]["state"] == "rejected"
    assert not client.get("/api/enrichment/review", params={"library_id": library_id, "reason": "suggested"}).json()["items"]
    (folder / "README.md").write_text(f"# Source\nReference {listing(2)}", encoding="utf-8")
    scan_items(factory, library_id)
    assert candidates()[IDS[2]]["state"] == "suggested"
    assert candidates()[IDS[1]]["state"] == "rejected"
    trusted = candidates()[IDS[0]]
    assert all(field["current"] != field["proposed"] for field in trusted["fields"])
    def searchable():
        items = client.get("/api/assets", params={"q": "Quillfixture", "library_id": library_id}).json()["items"]
        return any(row["id"] == item_id for row in items)

    assert not searchable()
    action(client, item_id, trusted, "lock_fields", ["description"])
    assert searchable()
    replacement = action(client, item_id, candidates()[IDS[2]], "replace", replace=trusted["id"])
    assert candidates()[IDS[0]]["state"] == "unlinked"
    assert not searchable()
    undo = client.post(f"/api/items/{item_id}/source-decisions/{replacement['decision_id']}/undo")
    assert undo.is_success and searchable()
    action(client, item_id, candidates()[IDS[0]], "unlink")
    assert not searchable()
    action(client, item_id, candidates()[IDS[2]], "confirm")
    with factory() as db:
        occurrence = db.get(CatalogOccurrence, item_id)
        assert occurrence.license_status == "unknown" and occurrence.allowed_operations_json is None
        decisions = db.scalars(select(CatalogDecision).where(CatalogDecision.item_id == item_id,
                                                              CatalogDecision.scope == "source_review")).all()
        assert len(decisions) == 6 and all(row.actor_id for row in decisions)
        virtual_id = db.scalar(select(CatalogItem.id).where(CatalogItem.library_id == library_id,
                                                            CatalogItem.asset_id.is_(None)).limit(1))
    assert virtual_id
    result = client.post(f"/api/items/{virtual_id}/web-sources", json={
        "url": listing(4), "summary": "Reviewed virtual description", "use_as_description": True,
    })
    assert result.status_code == 201, result.text
    assert review(client, virtual_id)["description"] == "Reviewed virtual description"


def test_batch_reports_stale_rows_and_manual_reference_survives_evidence_removal(app_client, tmp_path):
    client, factory, _ = app_client
    root = tmp_path / "source-batch"
    folder = motion_pack(root, "Batch A", shortcut=0)
    motion_pack(root, "Batch B", shortcut=1)
    _login(client)
    library_id = _create(client, root)
    ids = scan_items(factory, library_id)
    reviews = []
    for name in ("Batch A", "Batch B"):
        item_id = ids[name]
        candidate = review(client, item_id)["candidates"][0]
        reviews.append({"item_id": item_id, "source_id": candidate["id"], "action": "confirm",
                        "expected_revision": candidate["revision"] if name == "Batch A" else "0" * 64})
    response = client.post("/api/enrichment/review/batch", json={"reviews": reviews})
    assert response.is_success, response.text
    applied, conflict = response.json()["results"]
    assert applied["status"] == 200 and conflict["status"] == 409 and conflict["reason"]
    manual = client.post(f"/api/items/{ids['Batch A']}/web-sources", json={"url": listing(0)})
    assert manual.status_code == 201, manual.text
    (folder / "Reference.url").unlink()
    scan_items(factory, library_id)
    candidates = {row["evidence"]: row["state"] for row in review(client, ids["Batch A"])["candidates"]}
    assert candidates == {"manual_web_reference": "confirmed", "local_shortcut": "stale"}
    assert client.post(f"/api/items/{ids['Batch A']}/source-decisions/{applied['decision_id']}/undo").status_code == 409


def test_only_one_concurrent_review_can_apply_a_candidate_revision(app_client, tmp_path):
    client, factory, _ = app_client
    root = tmp_path / "concurrent-review"
    motion_pack(root, "Review", shortcut=0)
    _login(client)
    library_id = _create(client, root)
    item_id = scan_items(factory, library_id)["Review"]
    candidate = review(client, item_id)["candidates"][0]
    start = Barrier(2)

    def decide(choice):
        start.wait(timeout=5)
        return client.post(f"/api/items/{item_id}/source-decisions", json={
            "source_id": candidate["id"], "expected_revision": candidate["revision"], "action": choice,
        })

    with ThreadPoolExecutor(max_workers=2) as pool:
        responses = list(pool.map(decide, ("confirm", "reject")))
    assert sorted(response.status_code for response in responses) == [200, 409]
    with factory() as db:
        decisions = db.scalars(select(CatalogDecision).where(CatalogDecision.item_id == item_id,
                                                              CatalogDecision.scope == "source_review")).all()
        assert len(decisions) == 1 and decisions[0].is_current
