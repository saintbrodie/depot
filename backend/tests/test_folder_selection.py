"""I4–I7 folder selection and its compatibility boundary."""
import json

import pytest
from sqlalchemy import select

from app.models import Asset
from app.services.indexer import scan_library
from app.services.scope_rules import ScopeRules, scope_visible


def selected(*paths, **options):
    return {"scope_version": 2, "selection_mode": "selected", "include_paths": list(paths), **options}


def login(client):
    assert client.post("/api/auth/login", json={"username": "admin", "password": "test-admin-pass-123"}).is_success


def test_selection_visibility_restore_and_coverage(app_client, tmp_path):
    from app.core.security import create_api_token
    from app.mcp_server.server import invoke_tool
    from app.models import User
    client, factory, _ = app_client
    login(client)
    root = tmp_path / "Collection"
    for path in ("Graphics/Art", "Graphics/Archive", "Motion", "Other"):
        folder = root / path
        folder.mkdir(parents=True)
        (folder / "note.txt").write_bytes(b"synthetic")
    (root / "root.txt").write_bytes(b"root")
    lib = client.post("/api/libraries", json={"name": "Collection", "root_path": str(root)}).json()["id"]
    with factory() as db:
        scan_library(db, lib)
        ids = dict(db.execute(select(Asset.relative_path, Asset.id).where(Asset.library_id == lib)).all())
        actor = db.scalar(select(User).where(User.username == "artist"))
        token = create_api_token(db, actor, "scope reader", ["search", "preview", "download"])[0]
    headers = {"Authorization": f"Bearer {token}"}
    search = {"library_id": lib, "limit": 1, "mode": "keyword"}
    cursor = client.post("/api/search/context", json=search, headers=headers).json()["next_cursor"]
    assert cursor
    outside = ids["Other/note.txt"]
    assert client.post(f"/api/favorites/{outside}").is_success
    endpoint = f"/api/libraries/{lib}/discovery-policy"
    def apply(config):
        body = {"discovery_config": config}
        preview = client.post(endpoint + "/preview", json=body)
        assert preview.is_success, preview.text
        saved = client.post(endpoint + "/apply", json={**body, "confirmation": preview.json()["confirmation"]})
        assert saved.is_success, saved.text
    apply(selected("Graphics/Art", "Motion", exclude_paths=["Graphics/Archive"]))
    assert client.post("/api/search/context", json={**search, "cursor": cursor}, headers=headers).status_code == 409
    assert client.get(f"/api/downloads/assets/{outside}", headers=headers).status_code == 404
    criteria = {**search, "limit": 10}
    context = client.post("/api/search/context", json=criteria, headers=headers).json()
    assert {c["id"] for c in context["candidates"]} == {ids["Motion/note.txt"], ids["Graphics/Art/note.txt"]}
    from app.services.catalog_access import source_analysis_access
    with factory() as db:
        assert db.scalar(select(Asset.id).where(Asset.id == outside, source_analysis_access())) is None
        mcp = invoke_tool(db, "search_asset_context", criteria, api_token=token)
        assert {c["id"] for c in mcp["candidates"]} == {c["id"] for c in context["candidates"]}
    assert client.get(f"/api/downloads/assets/{outside}").status_code == 404
    assert client.get("/api/assets", params={"library_id": lib}).json()["total"] == 2
    (root / "Motion/new.txt").write_bytes(b"new child")
    (root / "New").mkdir()
    (root / "New/unknown.txt").write_bytes(b"new sibling")
    with factory() as db:
        result = scan_library(db, lib)
        assert result["status"] == "completed" and result["discovered"] == 3
        assert json.loads(result["coverage"]["selector_json"])["include_paths"] == ["Graphics/Art", "Motion"]
        assert db.get(Asset, outside).availability_status == "available"
    apply({"scope_version": 2, "selection_mode": "all", "exclude_paths": ["Graphics/Archive"]})
    assert client.get(f"/api/assets/{outside}").json()["is_favorite"]
    assert client.get(f"/api/downloads/assets/{outside}").content == b"synthetic"
    with factory() as db:
        assert scan_library(db, lib)["discovered"] == 6


def test_partial_review_and_reserved_tree_browsing(app_client, tmp_path):
    from app.models import Library, User
    from app.services.discovery_policy import issue_confirmation, review_policy
    from app.services.handler_contracts import DiscoveryRequest

    client, factory, _ = app_client
    login(client)
    root = tmp_path / "Selection"
    graphics = root / "Graphics"
    graphics.mkdir(parents=True)
    (graphics / "original.txt").write_bytes(b"synthetic")
    protected = root / "Managed"
    protected.mkdir()
    assert client.post("/api/libraries", json={"name": "Managed", "root_path": str(protected)}).is_success
    body = {"name": "Selection", "root_path": str(root), "discovery_config": selected("Graphics")}
    plan = client.post("/api/libraries/plan", json=body).json()
    lib_id = client.post("/api/libraries", json={**body, "confirmation": plan["confirmation"]}).json()["id"]
    listing = client.get("/api/libraries/browse", params={"within": str(root), "path": str(root)}).json()
    assert listing["managed"] == ["Managed"]
    assert client.get("/api/libraries/browse", params={"within": str(root), "path": str(protected)}).status_code == 403
    project = root / "Native"
    (project / "Content").mkdir(parents=True)
    (project / "Fixture.uproject").write_text("{}", encoding="utf-8")
    policy = f"/api/libraries/{lib_id}/discovery-policy"
    proposal = {"discovery_config": selected("Native/Content", exclude_paths=["Managed"])}
    assert client.post(policy + "/preview", json=proposal).status_code == 422
    with factory() as db:
        lib = db.get(Library, lib_id)
        user = db.scalar(select(User).where(User.username == "admin"))
        review = review_policy(db, lib, user.id, json.loads(lib.discovery_config_json),
                               request=DiscoveryRequest(cancelled=lambda: True))
        assert review.report["coverage"]["status"] == "cancelled"
        assert issue_confirmation(review, user.id) is None


def test_paged_folder_browse_and_selection_validation(app_client, tmp_path):
    client, _, _ = app_client
    login(client)
    root = tmp_path / "Many"
    root.mkdir()
    for i in range(501):
        (root / f"Folder{i:03}").mkdir()
    params = {"path": str(root), "page_size": 125}
    names = []
    while True:
        response = client.get("/api/libraries/browse", params=params)
        assert response.is_success, response.text
        page = response.json()
        names.extend(item["name"] for item in page["entries"])
        if not page["next_cursor"]:
            break
        params["cursor"] = page["next_cursor"]
    assert len(set(names)) == len(names) == 501
    cursor = client.get("/api/libraries/browse", params={"path": str(root)}).json()["next_cursor"]
    (root / "new").mkdir()
    assert client.get("/api/libraries/browse", params={"path": str(root), "cursor": cursor}).status_code == 409
    package = root / "Example.key" / "Media"
    package.mkdir(parents=True)
    for config in (selected(), selected("../escape"), selected("Example.key/Media"), selected("missing"),
                   selected("Folder001", scope_version=5), selected("Folder001", "folder001", case_sensitive=False)):
        assert client.post("/api/libraries/plan", json={
            "name": "Many", "root_path": str(root), "discovery_config": config,
        }).status_code == 422


def test_scope_projection_invalidates_and_falls_back_to_current_rules(app_client, tmp_path):
    from app.models import Library
    from app.services.catalog_access import refresh_scope_projection

    client, factory, _ = app_client
    login(client)
    root = tmp_path / "Indexed"
    (root / "Shown").mkdir(parents=True)
    (root / "Shown" / "leaf.txt").write_bytes(b"test")
    lib = client.post("/api/libraries", json={
        "name": "Indexed", "root_path": str(root), "discovery_config": selected("Shown"),
    }).json()["id"]
    with factory() as db:
        scan_library(db, lib)
        item = db.scalar(select(Asset).where(Asset.library_id == lib))
        asset_id = item.id
        def projection():
            return db.connection().exec_driver_sql(
                "SELECT visible FROM library_scope_visibility WHERE asset_id=?", (asset_id,)
            ).scalar()
        assert projection() == 1
        item.relative_path = "Outside/leaf.txt"
        db.commit()
        assert projection() is None
        assert client.get(f"/api/assets/{asset_id}").status_code == 404
        library = db.get(Library, lib)
        refresh_scope_projection(db, library)
        db.commit()
        assert projection() == 0
        library.discovery_config_json = json.dumps(selected("Outside"))
        db.commit()
        assert projection() is None
        assert client.get(f"/api/assets/{asset_id}").is_success
        refresh_scope_projection(db, library)
        db.commit()
        assert projection() == 1


@pytest.mark.parametrize("sensitive", [True, False])
def test_sql_and_selector_unicode_agree(app_client, sensitive):
    _, factory, _ = app_client
    config = selected("Straße/Art", case_sensitive=sensitive, exclude_paths=["Straße/Art/Alt"])
    raw = json.dumps(config)
    scope = ScopeRules.parse(config)
    with factory() as db:
        for path in ("outside", "Straße", "STRASSE/art/file", "Straße/Art/test.txt", "Straße/Art/Alt/x"):
            expected = scope.decision(path) == "eligible" and not scope.contains_exclusion(path)
            assert scope_visible(raw, path) == expected
            assert db.connection().exec_driver_sql("SELECT depot_scope_visible(?, ?)", (raw, path)).scalar() == expected


def test_review_job_cancel_restore_and_stale_inventory(app_client, tmp_path, monkeypatch):
    import time
    from threading import Event
    from app.services import jobs

    client, factory, _ = app_client
    login(client)
    root = tmp_path / "Reviews"
    for name in ("Graphics", "Other"):
        (root / name).mkdir(parents=True)
        (root / name / "sample.txt").write_bytes(b"synthetic")
    lib = client.post("/api/libraries", json={"name": "Reviews", "root_path": str(root)}).json()["id"]
    with factory() as db:
        scan_library(db, lib)
    base = f"/api/libraries/{lib}/discovery-policy"
    body = {"discovery_config": selected("Graphics")}
    def queue():
        reply = client.post(base + "/reviews", json=body)
        assert reply.status_code == 202, reply.text
        return reply.json()["id"]
    def complete():
        job = queue()
        until = time.monotonic() + 30
        while time.monotonic() < until:
            reply = client.get(f"{base}/reviews/{job}")
            assert reply.is_success, reply.text
            if reply.json()["status"] not in {"queued", "running"}:
                assert reply.json()["status"] == "completed", reply.text
                return reply.json()["report"]
            time.sleep(0.1)
        pytest.fail("Review worker did not finish")
    started, resume = Event(), Event()
    original = jobs.run_policy_review
    def pause(*args):
        started.set()
        assert resume.wait(15)
        return original(*args)
    with monkeypatch.context() as patch:
        patch.setattr(jobs, "run_policy_review", pause)
        job = queue()
        try:
            assert started.wait(15)
            assert client.delete(f"{base}/reviews/{job}").json()["status"] == "cancelled"
        finally:
            resume.set()
    assert client.get(f"{base}/reviews/{job}").json()["report"] is None
    report = complete()
    assert report["hidden_samples"] == ["Other/sample.txt"] and report["existing_without_match"] == 0
    assert report["raw_files"] == 1 and report["observed_bytes"] == len(b"synthetic")
    (root / "Graphics" / "new.txt").write_bytes(b"synthetic new member")
    assert client.post(base + "/apply", json={**body, "confirmation": report["confirmation"]}).status_code == 409
    report = complete()
    assert client.post(base + "/apply", json={**body, "confirmation": report["confirmation"]}).is_success
    previous = client.get(base + "/history").json()
    assert len(previous) == 1 and previous[0]["mode"] == "automatic"
    body["discovery_config"] = previous[0]["discovery_config"]
    restore = complete()
    assert restore["restored_count"] == 1
    assert client.post(base + "/apply", json={**body, "confirmation": restore["confirmation"]}).is_success
