"""Security, path traversal, RBAC, offline preservation, relocation, downloads, search, and MCP tests."""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest
from sqlalchemy import select

from app.core.path_guard import PathSecurityError, safe_resolve_under_root
from app.core.security import create_api_token
from app.mcp_server.server import McpAuthError, invoke_tool
from app.models import Asset, Collection, Library, Tag, User
from app.models.catalog import CatalogOccurrence
from app.services.archives import clear_archive_cache, enforce_archive_cache_limit
from app.services.indexer import apply_library_relocation, preview_library_relocation, scan_library


def test_path_traversal_blocked(tmp_path: Path):
    root = tmp_path / "lib"
    root.mkdir()
    outside = tmp_path / "secret.txt"
    outside.write_text("secret")

    with pytest.raises(PathSecurityError):
        safe_resolve_under_root(str(root), "../secret.txt")
    with pytest.raises(PathSecurityError):
        safe_resolve_under_root(str(root), "sub/../../secret.txt")
    with pytest.raises(PathSecurityError):
        safe_resolve_under_root(str(root), "C:\\Windows\\System32")
    with pytest.raises(PathSecurityError):
        safe_resolve_under_root(str(root), "/etc/passwd")
    with pytest.raises(PathSecurityError):
        safe_resolve_under_root(str(root), "bad\x00name")


def test_asset_url_slug_resolves_same_asset_and_permissions(app_client):
    client, factory, _ = app_client
    assert client.post("/api/auth/login", json={"username": "admin", "password": "test-admin-pass-123"}).status_code == 200
    with factory() as db:
        library = db.scalar(select(Library))
        assert scan_library(db, library.id)["status"] == "completed"

    listing = client.get("/api/assets", params={"q": "Dragon"}).json()["items"]
    asset = next(item for item in listing if "Dragon" in item["title"])
    asset_url = f"/api/assets/{asset['id']}"
    alias_url = f"/api/assets/{asset['url_slug']}"
    assert asset["url_slug"].startswith("dragon-")
    assert client.get(asset_url).json()["url_slug"] == asset["url_slug"]
    assert client.get(alias_url).json()["id"] == asset["id"]

    response = client.patch(asset_url, json={"title": "Revised Dragon Rig"})
    assert response.status_code == 200
    detail = client.get(alias_url).json()
    assert detail["title"] == "Revised Dragon Rig"
    assert detail["url_slug"] == asset["url_slug"]

    with factory() as db:
        occurrence = db.scalar(select(CatalogOccurrence).where(
            CatalogOccurrence.container_asset_id == asset["id"], CatalogOccurrence.member_key == "",
        ))
        occurrence.allowed_operations_json = "[]"
        db.commit()
    assert client.get(asset_url).status_code == 404
    assert client.get(alias_url).status_code == 404


def test_no_login_shared_collection_editing_is_opt_in_and_scoped(app_client):
    client, factory, _ = app_client
    credentials = {"username": "admin", "password": "test-admin-pass-123"}
    assert client.post("/api/auth/login", json=credentials).status_code == 200
    team = client.post("/api/collections", json={"name": "Office references", "scope": "team"}).json()
    personal = client.post("/api/collections", json={"name": "Private references", "scope": "personal"}).json()
    team_url = f"/api/collections/{team['id']}"
    personal_url = f"/api/collections/{personal['id']}"
    with factory() as db:
        lib = db.scalar(select(Library))
        assert scan_library(db, lib.id)["status"] == "completed"
        visible, hidden = db.scalars(select(Asset).order_by(Asset.id).limit(2)).all()
        visible_id, hidden_id = visible.id, hidden.id
        source = db.scalar(select(CatalogOccurrence).where(
            CatalogOccurrence.container_asset_id == hidden_id, CatalogOccurrence.member_key == "",
        ))
        source.allowed_operations_json = "[]"
        db.commit()
        admin = db.scalar(select(User).where(User.username == "admin"))
        raw_token, _ = create_api_token(db, admin, name="Collection boundary")

    settings_url = "/api/auth/access-settings"
    assert client.patch(settings_url, json={"auth_required": False}).status_code == 200
    client.post("/api/auth/logout")
    assert client.get("/api/auth/config").json()["allow_guest_collection_editing"] is False
    assert client.patch(team_url, json={"name": "Disabled edit"}).status_code == 403
    assert client.patch(settings_url, json={"allow_guest_collection_editing": True}).status_code == 403

    assert client.post("/api/auth/login", json=credentials).status_code == 200
    change = client.patch(settings_url, json={"allow_guest_collection_editing": True})
    assert change.status_code == 200 and change.json()["allow_guest_collection_editing"] is True
    client.post("/api/auth/logout")
    guest = client.get("/api/auth/me").json()
    assert guest["user"]["is_guest"] and not guest["is_authenticated_session"]
    assert guest["allow_guest_collection_editing"] is True

    result = client.post("/api/collections", json={"name": "Lobby refresh", "scope": "project", "project_code": "L01"})
    assert result.status_code == 201, result.text
    project_url = f"/api/collections/{result.json()['id']}"
    assert client.patch(project_url, json={"name": "Lobby refresh v2", "project_code": None}).json()["project_code"] is None
    assert client.get(project_url).json()["name"] == "Lobby refresh v2"
    assert client.patch(team_url, json={"description": "Materials for the office"}).status_code == 200
    for _ in range(2):
        assert client.post(f"{team_url}/assets", json={"asset_id": visible_id}).status_code == 200
    assert [item["id"] for item in client.get(team_url).json()["items"]] == [visible_id]
    assert client.delete(f"{team_url}/assets/{visible_id}").status_code == 200
    assert client.get(team_url).json()["items"] == []

    assert client.post(f"{team_url}/assets", json={"asset_id": hidden_id}).status_code == 404
    assert client.delete(f"{team_url}/assets/{hidden_id}").status_code == 404
    assert client.post("/api/collections", json={"name": "Personal", "scope": "personal"}).status_code == 403
    assert client.patch(personal_url, json={"description": "Denied"}).status_code == 403
    assert client.post(f"{personal_url}/assets", json={"asset_id": visible_id}).status_code == 403
    assert client.delete(project_url).status_code == 403
    assert client.get("/api/admin/dashboard").status_code == 403
    assert client.post(f"/api/favorites/{visible_id}").status_code == 403
    assert client.post("/api/smart-collections", json={"name": "Dynamic", "definition": {}}).status_code == 403
    assert client.patch(team_url, json={"description": "Bearer edit"}, headers={
        "Authorization": f"Bearer {raw_token}",
    }).status_code == 403

    assert client.post("/api/auth/login", json=credentials).status_code == 200
    assert client.patch(settings_url, json={"auth_required": True}).status_code == 200
    client.post("/api/auth/logout")
    assert client.patch(project_url, json={"name": "Denied"}).status_code == 401
    assert client.post("/api/auth/login", json=credentials).status_code == 200
    assert client.patch(settings_url, json={"auth_required": False, "allow_guest_collection_editing": False}).status_code == 200
    client.post("/api/auth/logout")
    assert client.patch(project_url, json={"name": "Disabled edit"}).status_code == 403
    assert client.get(project_url).json()["name"] == "Lobby refresh v2"


def test_offline_preserves_catalog_and_relocation_preserves_ids(app_client, tmp_path: Path):
    client, factory, sample_dir = app_client
    with factory() as db:
        lib = db.scalar(select(Library))
        res = scan_library(db, lib.id)
        assert res["status"] == "completed"
        assert res["added"] >= 8
        count_before = res["added"]

        # Tag and favorite an asset
        asset = db.scalar(select(Asset).where(Asset.title.like("%3D Gaussians%")))
        assert asset is not None
        orig_id = asset.id

        # Simulate network share going offline (point root to nonexistent path)
        lib.root_path = str(tmp_path / "OFFLINE_SHARE")
        db.commit()
        off_res = scan_library(db, lib.id)
        assert off_res["status"] == "offline"
        assert off_res["preserved_assets"] == count_before
        assert db.get(Asset, orig_id).availability_status == "offline"

        # Relocate library to a copied directory (simulating drive letter change)
        moved = tmp_path / "NewDriveRoot"
        shutil.copytree(sample_dir, moved)
        preview = preview_library_relocation(db, lib.id, str(moved))
        assert preview["accessible"] is True
        assert preview["matched_count"] == count_before
        assert preview["missing_count"] == 0

        applied = apply_library_relocation(db, lib.id, str(moved))
        assert applied["matched_count"] == count_before
        db.refresh(asset)
        assert asset.id == orig_id
        assert asset.availability_status == "available"


def test_auth_rbac_search_downloads_and_mcp(app_client):
    client, factory, _sample_dir = app_client

    # Unauthenticated blocked
    assert client.get("/api/assets").status_code == 401

    # Standard user can browse, cannot hit admin routes
    r = client.post("/api/auth/login", json={"username": "artist", "password": "artist-pass-123"})
    assert r.status_code == 200
    assert client.get("/api/admin/dashboard").status_code == 403

    # Admin login
    r = client.post("/api/auth/login", json={"username": "admin", "password": "test-admin-pass-123"})
    assert r.status_code == 200

    with factory() as db:
        lib = db.scalar(select(Library))
        scan_library(db, lib.id)

    # Search & facets
    sr = client.get("/api/assets?q=Gaussians")
    assert sr.status_code == 200
    data = sr.json()
    assert data["total"] >= 1
    gauss_id = data["items"][0]["id"]

    # Asset detail + manifest
    det = client.get(f"/api/assets/{gauss_id}")
    assert det.status_code == 200
    assert det.json()["package_format"] == "uplugin"
    man = client.get(f"/api/assets/{gauss_id}/manifest")
    assert man.status_code == 200
    assert man.json()["entry_count"] >= 2

    # Tag, collection, note, favorite
    assert client.post(f"/api/favorites/{gauss_id}").json()["is_favorite"] is True
    tag_res = client.post(f"/api/assets/{gauss_id}/tags", json={"name": "Gaussian Splat"})
    assert tag_res.status_code == 200
    col_res = client.post("/api/collections", json={"name": "R&D Tools", "scope": "team"})
    assert col_res.status_code == 201
    col_id = col_res.json()["id"]
    assert client.post(f"/api/collections/{col_id}/assets", json={"asset_id": gauss_id}).status_code == 200

    # On-demand ZIP download for extracted folder + HTTP Range resume
    dl = client.get(f"/api/downloads/assets/{gauss_id}")
    assert dl.status_code == 200
    assert dl.headers.get("X-Depot-Delivery-Mode") == "zip_cache"
    assert len(dl.content) > 100

    # Resumable direct download on standalone zip asset
    zip_search = client.get("/api/assets?package_format=zip").json()
    assert zip_search["total"] >= 1
    zip_id = zip_search["items"][0]["id"]
    part = client.get(f"/api/downloads/assets/{zip_id}", headers={"Range": "bytes=0-31"})
    assert part.status_code == 206
    assert len(part.content) == 32

    # Clear archive cache
    clear_archive_cache()

    # Admin dashboard & export
    assert client.get("/api/admin/dashboard").status_code == 200
    assert client.get("/api/admin/export?fmt=csv").status_code == 200
    assert client.get("/api/admin/export?fmt=json").status_code == 200

    # Active jobs endpoint & duplicate scan job protection
    aj = client.get("/api/jobs/active")
    assert aj.status_code == 200
    assert "active" in aj.json() and "recently_finished" in aj.json()
    libs = client.get("/api/libraries").json()["items"]
    lid = libs[0]["id"]
    j1 = client.post(f"/api/libraries/{lid}/scan", json={"force": False})
    assert j1.status_code == 200
    j2 = client.post(f"/api/libraries/{lid}/scan", json={"force": False})
    assert j2.status_code == 200
    assert j2.json()["job_id"] == j1.json()["job_id"]
    assert j2.json()["already_running"] is True
    client.post(f"/api/admin/jobs/{j1.json()['job_id']}/cancel")

    # Publisher cleanup: bulk set_publisher, auto-detect duplicates, merge
    two_ids = [it["id"] for it in client.get("/api/assets?page_size=2").json()["items"]]
    assert len(two_ids) == 2
    assert client.post("/api/assets/bulk", json={"asset_ids": [two_ids[0]], "action": "set_publisher", "publisher": "Vigilante"}).status_code == 200
    assert client.post("/api/assets/bulk", json={"asset_ids": [two_ids[1]], "action": "set_publisher", "publisher": "Vigilante, LLC"}).status_code == 200
    pubs_res = client.get("/api/admin/publishers").json()
    assert any(s["key"] == "vigilante" for s in pubs_res["suggestions"])
    m_res = client.post("/api/admin/publishers/merge", json={"source_publishers": ["Vigilante", "Vigilante, LLC"], "target_publisher": "Vigilante"})
    assert m_res.status_code == 200
    assert m_res.json()["matched_assets"] == 2
    assert client.get(f"/api/assets/{two_ids[1]}").json()["publisher"] == "Vigilante"
    assert "publisher" in client.get(f"/api/assets/{two_ids[1]}").json()["manual_override_fields"]

    # Tag merge (including asset having both tags)
    t1 = client.post(f"/api/assets/{two_ids[0]}/tags", json={"name": "SciFi"}).json()
    t2 = client.post(f"/api/assets/{two_ids[0]}/tags", json={"name": "Sci-Fi"}).json()
    client.post(f"/api/assets/{two_ids[1]}/tags", json={"name": "SciFi"})
    tm_res = client.post("/api/admin/tags/merge", json={"source_tag_ids": [t1["id"], t2["id"]], "target_name": "Sci-Fi"})
    assert tm_res.status_code == 200
    assert tm_res.json()["affected_assets"] >= 2

    # Self-registration toggle (disabled -> 403, enabled -> 201 standard user)
    assert client.get("/api/auth/config").json()["allow_self_registration"] is False
    assert client.post("/api/auth/register", json={"username": "newguy", "email": "new@local.depot", "display_name": "New Guy", "password": "newguy-password-1"}).status_code == 403
    assert client.patch("/api/auth/access-settings", json={"allow_self_registration": True}).status_code == 200
    reg = client.post("/api/auth/register", json={"username": "newguy", "email": "new@local.depot", "display_name": "New Guy", "password": "newguy-password-1"})
    assert reg.status_code == 201
    assert reg.json()["user"]["role"] == "user"

    # Re-login as admin and verify No-Login Mode (read-only guest vs solo open admin)
    assert client.post("/api/auth/login", json={"username": "admin", "password": "test-admin-pass-123"}).status_code == 200
    assert client.patch("/api/auth/access-settings", json={"auth_required": False, "no_login_role": "user"}).status_code == 200
    client.post("/api/auth/logout")

    # Unauthenticated visitor in read-only No-Login Mode: can browse & download, CANNOT mutate or access admin
    assert client.get("/api/assets").status_code == 200
    guest_me = client.get("/api/auth/me").json()
    assert guest_me["user"]["role"] == "user"
    assert guest_me["user"]["is_guest"] is True
    assert guest_me["is_authenticated_session"] is False
    assert client.get("/api/admin/dashboard").status_code == 403
    assert client.post(f"/api/favorites/{gauss_id}").status_code == 403
    assert client.post(f"/api/assets/{gauss_id}/tags", json={"name": "Nope"}).status_code == 403
    assert client.post("/api/collections", json={"name": "Nope", "scope": "team"}).status_code == 403
    assert client.get(f"/api/downloads/assets/{zip_id}").status_code == 200
    assert client.post("/api/auth/login", json={"username": "guest", "password": "anything"}).status_code == 401

    # Admin can unlock via sign-in while still in read-only No-Login Mode
    assert client.post("/api/auth/login", json={"username": "admin", "password": "test-admin-pass-123"}).status_code == 200
    admin_me = client.get("/api/auth/me").json()
    assert admin_me["user"]["role"] == "admin"
    assert admin_me["user"]["is_guest"] is False
    assert admin_me["is_authenticated_session"] is True
    assert client.get("/api/admin/dashboard").status_code == 200

    # Solo Open Admin mode works without login
    assert client.patch("/api/auth/access-settings", json={"no_login_role": "admin"}).status_code == 200
    client.post("/api/auth/logout")
    assert client.get("/api/admin/dashboard").status_code == 200
    assert client.get("/api/auth/me").json()["user"]["role"] == "admin"

    # Switching Open Admin -> Read-Only Visitors auto-mints a session cookie so current admin stays unlocked
    assert client.patch("/api/auth/access-settings", json={"no_login_role": "user"}).status_code == 200
    assert client.get("/api/admin/dashboard").status_code == 200
    assert client.get("/api/auth/me").json()["is_authenticated_session"] is True

    # Guest user must not clutter /api/users
    assert all(u["username"] != "guest" for u in client.get("/api/users").json()["items"])

    # Restore strict auth_required for remaining assertions
    assert client.patch("/api/auth/access-settings", json={"auth_required": True, "allow_self_registration": False}).status_code == 200
    client.post("/api/auth/logout")
    assert client.get("/api/assets").status_code == 401
    # Re-login as admin for remaining checks
    assert client.post("/api/auth/login", json={"username": "admin", "password": "test-admin-pass-123"}).status_code == 200

    # MCP Server tool auth & execution
    with factory() as db:
        admin_user = db.scalar(select(User).where(User.username == "admin"))
        raw_token, _ = create_api_token(db, admin_user, name="MCP Client Test")

        with pytest.raises(McpAuthError):
            invoke_tool(db, "list_categories", {}, api_token=None)
        with pytest.raises(McpAuthError):
            invoke_tool(db, "list_categories", {}, api_token="dpt_bad_token")

        assert len(invoke_tool(db, "list_categories", {}, api_token=raw_token)["categories"]) >= 14
        assert len(invoke_tool(db, "list_collections", {}, api_token=raw_token)["collections"]) >= 1
        found = invoke_tool(db, "search_assets", {"query": "Dragon"}, api_token=raw_token)
        assert found["total"] >= 1
        d_id = found["assets"][0]["id"]
        assert invoke_tool(db, "get_asset_details", {"asset_id": d_id}, api_token=raw_token)["id"] == d_id
        assert "download_url" in invoke_tool(db, "get_asset_download_url", {"asset_id": d_id}, api_token=raw_token)
        assert "network_path" in invoke_tool(db, "get_asset_source_path", {"asset_id": d_id}, api_token=raw_token)
        assert "previews" in invoke_tool(db, "get_asset_preview", {"asset_id": gauss_id}, api_token=raw_token)


def test_admin_network_lan_settings(app_client):
    client, _factory, _sample_dir = app_client

    # Standard user cannot read or mutate network settings
    assert client.post("/api/auth/login", json={"username": "artist", "password": "artist-pass-123"}).status_code == 200
    assert client.get("/api/admin/network").status_code == 403
    assert client.patch("/api/admin/network", json={"expose_to_lan": True, "auto_restart": False}).status_code == 403

    # Admin can inspect and toggle LAN exposure and port safely without restarting test process
    assert client.post("/api/auth/login", json={"username": "admin", "password": "test-admin-pass-123"}).status_code == 200
    get_res = client.get("/api/admin/network")
    assert get_res.status_code == 200
    net = get_res.json()
    assert net["expose_to_lan"] is False
    assert "configured_port" in net and "effective_port" in net
    assert isinstance(net["lan_urls"], list) and len(net["lan_urls"]) >= 1
    assert "New-NetFirewallRule" in net["firewall_command"]

    patch_on = client.patch("/api/admin/network", json={"expose_to_lan": True, "auto_restart": False})
    assert patch_on.status_code == 200
    on_data = patch_on.json()
    assert on_data["expose_to_lan"] is True
    assert on_data["restarting"] is False
    assert on_data["restart_required"] is True

    # Invalid ports rejected (422)
    assert client.patch("/api/admin/network", json={"port": 0, "auto_restart": False}).status_code == 422
    assert client.patch("/api/admin/network", json={"port": 70000, "auto_restart": False}).status_code == 422

    # Occupied port rejected (409)
    import socket
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as blocker:
        blocker.bind(("0.0.0.0", 0))
        blocker.listen(1)
        busy_port = blocker.getsockname()[1]
        assert client.patch("/api/admin/network", json={"port": busy_port, "auto_restart": False}).status_code == 409

    # Valid port change persists and updates firewall command
    patch_port = client.patch("/api/admin/network", json={"port": 8085, "auto_restart": False})
    assert patch_port.status_code == 200
    p_data = patch_port.json()
    assert p_data["configured_port"] == 8085
    assert p_data["restart_required"] is True
    assert "-LocalPort 8085" in p_data["firewall_command"]

    # Persists on subsequent GET
    latest = client.get("/api/admin/network").json()
    assert latest["expose_to_lan"] is True
    assert latest["configured_port"] == 8085

    # Toggle back off and restore default port
    patch_off = client.patch("/api/admin/network", json={"expose_to_lan": False, "port": 8000, "auto_restart": False})
    assert patch_off.status_code == 200
    assert patch_off.json()["expose_to_lan"] is False
    assert patch_off.json()["configured_port"] == 8000


def test_admin_lockout_guard_link_fixes_and_spa_asset_route(app_client):
    from app.models.asset import AssetLink

    client, factory, _sample_dir = app_client
    assert client.post("/api/auth/login", json={"username": "admin", "password": "test-admin-pass-123"}).status_code == 200

    with factory() as db:
        lib = db.scalar(select(Library))
        scan_library(db, lib.id)
        admin_user = db.scalar(select(User).where(User.username == "admin"))
        admin_id = admin_user.id

        # Ensure a broken link exists for Issue Center actions test
        any_asset = db.scalar(select(Asset))
        link = AssetLink(
            asset_id=any_asset.id,
            url="https://example.com/old-listing",
            normalized_url="https://example.com/old-listing",
            marketplace="fab",
            status="broken",
            last_error="404 Not Found",
        )
        db.add(link)
        db.commit()
        db.refresh(link)
        link_id = link.id

    # Self-demote and self-disable blocked
    assert client.patch(f"/api/users/{admin_id}", json={"role": "user"}).status_code == 400
    assert client.patch(f"/api/users/{admin_id}", json={"is_active": False}).status_code == 400

    # Issue center link update & recheck
    assert client.patch(f"/api/admin/links/{link_id}", json={"url": "ftp://bad"}).status_code == 400
    upd = client.patch(f"/api/admin/links/{link_id}", json={"url": "https://www.fab.com/listings/fixed"})
    assert upd.status_code == 200
    assert upd.json()["status"] == "pending"
    assert upd.json()["url"] == "https://www.fab.com/listings/fixed"

    rec = client.post(f"/api/admin/links/{link_id}/recheck")
    assert rec.status_code == 200
    assert "job_id" in rec.json()
    client.post(f"/api/admin/jobs/{rec.json()['job_id']}/cancel")

    # SPA route /assets/<uuid> returns 200 HTML instead of 404 from static mount shadowing
    from app.config import PROJECT_ROOT
    if (PROJECT_ROOT / "frontend" / "dist" / "index.html").is_file():
        spa = client.get("/assets/12345678-1234-1234-1234-1234567890ab")
        assert spa.status_code == 200
        assert "text/html" in spa.headers.get("content-type", "")
