"""Source contexts remain independent when content or occurrences are shared."""

from pathlib import Path
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import event, select, update

from app.config import get_settings
from app.core.security import create_api_token, resolve_api_token
from app.core.token_activity import flush_token_activity
from app.mcp_server.server import McpAuthError, invoke_tool
from app.models.asset import Asset, AssetPreview, AssetVersion
from app.models.catalog import CatalogLibraryGrant, CatalogLibraryPolicy, CatalogOccurrence, CatalogRelationship
from app.models.job import AppSetting, BackgroundJob
from app.models.library import Library
from app.models.taxonomy import AssetTag, Collection, CollectionAsset, Tag
from app.models.user import ApiToken, User
from app.services.catalog import sync_physical_item
from app.services.catalog_access import Operation, asset_access, bulk_search_access, relationship_access
from app.services.search import sync_asset_fts


def test_token_reads_remain_read_only_and_revocation_is_live(app_client):
    _, factory, _ = app_client
    with factory() as db:
        user = db.scalar(select(User).where(User.username == "artist"))
        raw, token = create_api_token(db, user, "activity", ["search"])
        token_id, user_id = token.id, user.id
        engine = db.get_bind()
    statements = []

    def capture(_conn, _cursor, statement, _params, _ctx, _many):
        statements.append(statement)

    with engine.connect() as writer:
        writer.exec_driver_sql("BEGIN IMMEDIATE")
        event.listen(engine, "before_cursor_execute", capture)
        try:
            with factory() as db:
                assert resolve_api_token(db, raw)[1].last_used_at is None
                assert resolve_api_token(db, raw)[0].id == user_id
        finally:
            event.remove(engine, "before_cursor_execute", capture)
            writer.rollback()
    assert len(statements) == 2
    assert all(statement.lstrip().upper().startswith("SELECT") for statement in statements)
    flush_token_activity(engine)

    with factory() as db:
        assert db.get(ApiToken, token_id).last_used_at is not None
        assert resolve_api_token(db, raw) is not None
        with engine.begin() as connection:
            connection.execute(update(ApiToken).where(ApiToken.id == token_id).values(
                expires_at=datetime.now(timezone.utc) - timedelta(days=1),
            ))
        assert resolve_api_token(db, raw) is None
        with engine.begin() as connection:
            connection.execute(update(ApiToken).where(ApiToken.id == token_id).values(expires_at=None, is_active=False))
        assert resolve_api_token(db, raw) is None


def test_duplicate_bytes_and_shared_occurrence_keep_source_permissions(app_client, tmp_path: Path):
    client, factory, _ = app_client
    payload = b"identical synthetic texture bytes"
    with factory() as db:
        artist = db.scalar(select(User).where(User.username == "artist"))
        admin = db.scalar(select(User).where(User.username == "admin"))
        assets, previews, libraries = [], [], []
        for name, grants in (("Hidden", [admin]), ("Visible", [artist, admin])):
            root = tmp_path / name
            root.mkdir()
            (root / "oak.png").write_bytes(payload)
            lib = Library(name=name, root_path=str(root), library_type="textures")
            db.add(lib)
            db.flush()
            libraries.append(lib.id)
            db.add(CatalogLibraryPolicy(library_id=lib.id, revision="test-policy"))
            db.add_all(
                CatalogLibraryGrant(library_id=lib.id, user_id=person.id, operation=operation)
                for person in grants for operation in ("search", "preview", "download")
            )
            asset = Asset(
                library_id=lib.id, relative_path="oak.png", title=f"Oak {name}", original_name="oak.png",
                slug=f"oak-{name.lower()}", package_format="png", publisher=name,
            )
            db.add(asset)
            db.flush()
            assets.append(asset.id)
            sync_physical_item(db, lib, asset, kind="image", handler_id="test")
            sync_asset_fts(db, asset.id)
            preview = AssetPreview(
                asset_id=asset.id, origin="test", media_type="image", source_relative_path="oak.png",
                cached_filename=f"{name}.webp", mime_type="image/webp",
            )
            db.add(preview)
            db.flush()
            previews.append(preview.id)
            (get_settings().thumbnails_dir / f"{name}.webp").write_bytes(name.encode())
            source = db.get(CatalogOccurrence, asset.id)
            source.owner = f"{name} owner"
            source.license_status = "known"
            source.license_reference = f"{name} license"
            source.provenance_json = f'{{"source": "{name} project"}}'
            source.allowed_operations_json = (
                '["search","preview","download"]' if name == "Hidden" else '["search","preview"]'
            )
        hidden_id, visible_id = assets
        hidden_lib, _ = libraries
        db.add_all([
            CatalogRelationship(
                id="other-copy", parent_id=visible_id, occurrence_id=hidden_id, role="reference",
                method="test", evidence="identical bytes", evidence_revision="1", confidence=1, decision="accepted",
            ),
            CatalogRelationship(
                id="same-occurrence", parent_id=hidden_id, occurrence_id=visible_id, role="reference",
                method="test", evidence="shared file", evidence_revision="1", confidence=1, decision="accepted",
            ),
            BackgroundJob(job_type="scan_library", status="queued", library_id=hidden_lib),
        ])
        tag = Tag(name="Hidden tag", slug="hidden-tag")
        col = Collection(name="Shared", slug="shared", owner_id=admin.id)
        db.add_all([tag, col])
        db.flush()
        db.add_all(
            [AssetTag(asset_id=hidden_id, tag_id=tag.id)]
            + [CollectionAsset(collection_id=col.id, asset_id=asset_id) for asset_id in assets]
        )
        db.commit()
        col_id = col.id
        artist_id = artist.id
        read, _ = create_api_token(db, artist, name="read only", scopes=["read"])
        search, _ = create_api_token(db, artist, name="search only", scopes=["search"])
        admin_search, _ = create_api_token(db, admin, name="admin search", scopes=["search"])
        download, _ = create_api_token(db, admin, name="download only", scopes=["download"])
        assert not relationship_access(db, "other-copy", artist_id, Operation.SEARCH)
        assert not relationship_access(db, "same-occurrence", artist_id, Operation.PREVIEW)
        assert relationship_access(db, "same-occurrence", admin.id, Operation.PREVIEW)
        assert not relationship_access(db, "same-occurrence", admin.id, Operation.DOWNLOAD)
        assert invoke_tool(db, "search_assets", {"query": "Oak"}, api_token=read)["total"] == 1
        with pytest.raises(McpAuthError):
            invoke_tool(db, "get_asset_download_url", {"asset_id": visible_id}, api_token=read)

    def bearer(token):
        return {"Authorization": f"Bearer {token}"}

    read_header = bearer(read)
    hidden_preview, visible_preview = previews
    admin_results = client.get("/api/assets?q=oak", headers=bearer(admin_search)).json()
    assert {"Hidden", "Visible"} == {entry["value"] for entry in admin_results["facets"]["publishers"]}
    results = client.get("/api/assets?q=oak", headers=read_header).json()
    assert results["total"] == 1
    assert [row["id"] for row in results["items"]] == [visible_id]
    assert hidden_lib not in {lib["id"] for lib in results["facets"]["libraries"]}
    assert "Hidden" not in str(results["facets"])
    assert client.get(f"/api/assets/{hidden_id}", headers=read_header).status_code == 404
    assert client.get(f"/api/assets/{hidden_id}/manifest", headers=read_header).status_code == 404
    assert client.get(f"/api/libraries/{hidden_lib}", headers=read_header).status_code == 404
    assert client.get(f"/api/media/thumbnails/{hidden_preview}", headers=read_header).status_code == 404
    assert client.get(f"/api/media/thumbnails/{visible_preview}", headers=read_header).content == b"Visible"
    assert client.get(f"/api/media/thumbnails/{visible_preview}", headers=bearer(search)).status_code == 403
    assert client.get(f"/api/downloads/assets/{hidden_id}", headers=bearer(download)).content == payload
    assert client.get(f"/api/downloads/assets/{visible_id}", headers=bearer(download)).status_code == 404
    assert client.get("/api/jobs/active", headers=read_header).json()["active"] == []
    assert client.get("/api/tags", headers=read_header).json()["items"] == []
    assert client.get("/api/collections", headers=read_header).json()["items"][0]["asset_count"] == 1
    collection = client.get(f"/api/collections/{col_id}", headers=read_header).json()
    assert [row["id"] for row in collection["items"]] == [visible_id]
    assert client.get(f"/api/assets/{visible_id}", headers=read_header).json()["related_assets"] == []

    with factory() as db:
        source = db.get(CatalogOccurrence, visible_id)
        assert (source.owner, source.license_reference, source.provenance_json) == (
            "Visible owner", "Visible license", '{"source": "Visible project"}',
        )
        source.allowed_operations_json = '["search"]'
        db.commit()
    assert client.get(f"/api/media/thumbnails/{visible_preview}", headers=read_header).status_code == 404
    # Both grant and occurrence changes must invalidate already-warm catalog facets.
    with factory() as db:
        db.delete(db.get(CatalogLibraryGrant, (libraries[1], artist_id, "search")))
        db.get(CatalogOccurrence, hidden_id).allowed_operations_json = '["preview"]'
        db.commit()
    assert client.get("/api/assets?q=oak", headers=read_header).json()["facets"]["publishers"] == []
    admin_facets = client.get("/api/assets?q=oak", headers=bearer(admin_search)).json()["facets"]
    assert admin_facets["publishers"] == [{"value": "Visible", "count": 1}]


def test_invalid_bearer_does_not_fall_back_and_token_cannot_mint_grants(app_client):
    client, factory, _ = app_client
    with factory() as db:
        db.get(AppSetting, "auth_required").value_json = "false"
        db.get(AppSetting, "no_login_role").value_json = '"admin"'
        admin = db.scalar(select(User).where(User.username == "admin"))
        token, _ = create_api_token(db, admin, name="legacy")
        db.commit()
    assert client.get("/api/assets").status_code == 200
    assert client.get("/api/assets", headers={"Authorization": "Bearer bad"}).status_code == 401
    assert client.get("/api/assets", headers={"Authorization": "Bearer"}).status_code == 401
    header = {"Authorization": f"Bearer {token}"}
    assert client.get("/api/admin/dashboard", headers=header).status_code == 403
    assert client.post("/api/auth/tokens", headers=header, json={"name": "test", "scopes": ["admin"]}).status_code == 403


def test_new_package_boundary_cannot_borrow_access_from_existing_source(app_client, tmp_path):
    client, factory, _ = app_client
    root = tmp_path / "fixture"
    folder = root / "Archive"
    folder.mkdir(parents=True)
    (folder / "source.zip").write_bytes(b"authorized contexts remain separate")
    with factory() as db:
        user = db.scalar(select(User).where(User.username == "artist"))
        library = Library(name="Synthetic Wrapper", root_path=str(root))
        db.add(library)
        db.flush()
        physical = Asset(library_id=library.id, relative_path="Archive/source.zip", title="Old source",
                         original_name="source.zip", slug="old-source", package_format="zip")
        wrapper = Asset(library_id=library.id, relative_path="Archive", title="New wrapper", original_name="Archive",
                        slug="new-wrapper", package_format="zip")
        db.add_all([physical, wrapper])
        db.flush()
        sync_physical_item(db, library, physical)
        sync_physical_item(db, library, wrapper)
        db.add(AssetVersion(asset_id=wrapper.id, label="Original", package_format="zip",
                            relative_path=physical.relative_path, is_primary=True))
        db.flush()
        occurrence = db.get(CatalogOccurrence, physical.id)
        occurrence.allowed_operations_json = '["search"]'
        token, _ = create_api_token(db, user, name="legacy download grant")
        source_id, wrapper_id = physical.id, wrapper.id
    headers = {"Authorization": f"Bearer {token}"}
    assert client.get(f"/api/assets/{wrapper_id}", headers=headers).status_code == 200
    assert client.get(f"/api/downloads/assets/{source_id}", headers=headers).status_code == 404
    assert client.get(f"/api/downloads/assets/{wrapper_id}", headers=headers).status_code == 404


def test_bulk_search_matches_point_access_for_denied_paths(app_client, tmp_path):
    _, factory, _ = app_client
    with factory() as db:
        user = db.scalar(select(User).where(User.username == "artist"))
        library = Library(name="Synthetic aliases", root_path=str(tmp_path),
                          discovery_config_json='{"case_sensitive": false}')
        db.add(library)
        db.flush()
        paths = ("Kit/Private.txt", "kit/PRIVATE.txt", "Kit", "Version wrapper", "Kit Extra/public.txt")
        assets = [Asset(library_id=library.id, relative_path=path, title=path,
                        original_name=Path(path).name, slug=f"fixture-{index}")
                  for index, path in enumerate(paths)]
        db.add_all(assets)
        db.flush()
        for asset in assets:
            sync_physical_item(db, library, asset)
        db.add(AssetVersion(asset_id=assets[3].id, label="Original", package_format="text",
                            relative_path=paths[0]))
        db.flush()
        occurrence = db.get(CatalogOccurrence, assets[0].id)
        occurrence.allowed_operations_json = '["preview"]'
        db.flush()
        scoped = select(Asset.relative_path).where(Asset.library_id == library.id)
        assert set(db.scalars(scoped.where(asset_access(user.id)))) == {paths[-1]}
        assert set(db.scalars(scoped.where(bulk_search_access(user.id)))) == {paths[-1]}
        occurrence.allowed_operations_json = '["preview", "search"]'
        db.flush()
        assert set(db.scalars(scoped.where(bulk_search_access(user.id)))) == set(paths)
