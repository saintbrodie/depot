"""M10 acceptance tests: indexed restricted-alias invariants, sub-second scale, and runtime folder exclusions."""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path

from sqlalchemy import select

from app.config import PROJECT_ROOT
from app.core.security import create_api_token
from app.models.asset import Asset, AssetVersion
from app.models.catalog import CatalogItem, CatalogOccurrence
from app.models.library import Library
from app.models.user import User
from app.services.automatic_discovery import AutomaticDiscoveryHandler
from app.services.catalog import sync_physical_item
from app.services.catalog_access import Operation, asset_access, bulk_search_access, visible_asset
from app.services.handler_contracts import DiscoveryRequest, ReadOnlyLibrary
from app.services.search import sync_asset_fts

SCRIPTS_DIR = PROJECT_ROOT / "backend" / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))


def test_m10_restricted_alias_invariants_and_query_plan(app_client, tmp_path: Path):
    client, factory, _ = app_client
    with factory() as db:
        artist = db.scalar(select(User).where(User.username == "artist"))
        lib = Library(name="AliasLib", library_type="automatic", root_path=str(tmp_path / "alias_root"))
        db.add(lib)
        db.flush()

        # 1. Container asset ("Kit") with child alias ("Kit/restricted.png")
        container = Asset(
            library_id=lib.id, relative_path="Kit", title="Kit Container",
            original_name="Kit", slug="kit", package_format="extracted_folder",
        )
        child = Asset(
            library_id=lib.id, relative_path="Kit/restricted.png", title="Child Secret",
            original_name="restricted.png", slug="child-secret", package_format="png",
        )
        # 2. Neighbor with similar prefix ("Kit2") MUST remain visible (not caught by prefix range!)
        neighbor = Asset(
            library_id=lib.id, relative_path="Kit2", title="Kit2 Neighbor",
            original_name="Kit2", slug="kit2", package_format="extracted_folder",
        )
        # 3. Asset referencing another restricted asset via AssetVersion.relative_path
        holder = Asset(
            library_id=lib.id, relative_path="Holder", title="Version Holder",
            original_name="Holder", slug="holder", package_format="extracted_folder",
        )
        ver_target = Asset(
            library_id=lib.id, relative_path="Shared/secret_v2.zip", title="Secret V2",
            original_name="secret_v2.zip", slug="secret-v2", package_format="zip",
        )
        db.add_all([container, child, neighbor, holder, ver_target])
        db.flush()
        db.add(AssetVersion(
            asset_id=holder.id, label="v2", package_format="zip",
            relative_path="Shared/secret_v2.zip", size_bytes=10,
        ))
        for a in (container, child, neighbor, holder, ver_target):
            sync_physical_item(db, lib, a, kind="other", handler_id="automatic")
            sync_asset_fts(db, a.id)
        db.flush()

        # Initially allow all -> all 5 visible
        for a in (container, child, neighbor, holder, ver_target):
            assert visible_asset(db, a.id, artist.id, Operation.SEARCH) is not None

        # Restrict child & ver_target live inside DB (zero stale cache!)
        db.get(CatalogOccurrence, child.id).allowed_operations_json = json.dumps(["preview"])
        db.get(CatalogOccurrence, ver_target.id).allowed_operations_json = json.dumps(["preview"])
        db.commit()
        assert set(db.scalars(select(Asset.id).where(bulk_search_access(artist.id)))) == set(
            db.scalars(select(Asset.id).where(asset_access(artist.id)))
        )

        assert visible_asset(db, child.id, artist.id, Operation.SEARCH) is None
        assert visible_asset(db, container.id, artist.id, Operation.SEARCH) is None  # child alias blocks parent
        assert visible_asset(db, neighbor.id, artist.id, Operation.SEARCH) is not None  # Kit2 must stay visible!
        assert visible_asset(db, ver_target.id, artist.id, Operation.SEARCH) is None
        assert visible_asset(db, holder.id, artist.id, Operation.SEARCH) is None  # version alias blocks holder

        # Check EXPLAIN QUERY PLAN uses the new additive indexes
        stmt = select(Asset.id).where(asset_access(artist.id, Operation.SEARCH))
        compiled = stmt.compile(dialect=db.get_bind().dialect, compile_kwargs={"literal_binds": True})
        plan_text = "\n".join(str(r[3]) for r in db.connection().exec_driver_sql(f"EXPLAIN QUERY PLAN {compiled}").fetchall())
        assert "ix_catalog_occ_root_rights" in plan_text or "ix_assets_lib_rel_lower" in plan_text


def test_m10_scale_subsecond_queries():
    from benchmark_m10_scale import run_scale_benchmark

    report = run_scale_benchmark(sizes=(2000,), restricted_counts=(25,))
    entry = report["benchmarks"][0]
    assert entry["visible_total"] == 1975
    assert entry["listing_ms"]["p95_ms"] < 1000.0
    assert entry["keyword_ms"]["p95_ms"] < 1000.0
    assert entry["agent_context_ms"]["p95_ms"] < 1000.0
    assert entry["health_ms"]["p95_ms"] < 1000.0


def test_m10_runtime_and_custom_dir_exclusions(tmp_path: Path):
    root = tmp_path / "mixed_dev"
    for rel in (
        "brand/logo.png",
        "__pycache__/cache.pyc",
        "node_modules/pkg/index.js",
        "tool/python/lib/site-packages/mod.py",
        ".venv/Lib/foo.py",
        ".pytest_cache/README.md",
        ".next/server.js",
        ".cache/data.bin",
        "build/artifact.txt",
        "dist/bundle.txt",
    ):
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b"\x89PNG\r\n\x1a\n" if rel.endswith(".png") else b"synthetic")

    reader = ReadOnlyLibrary("lib-excl", root)

    # Default Automatic discovery excludes dev/runtime/cache dirs cleanly
    default_res = AutomaticDiscoveryHandler({}, None).discover(reader, DiscoveryRequest())
    paths = {a.relative_path for a in default_res.assets}
    assert "brand/logo.png" in paths
    assert "build/artifact.txt" in paths  # optional preset, not excluded by default
    assert "dist/bundle.txt" in paths
    for hidden in ("__pycache__", "node_modules", "site-packages", ".venv", ".pytest_cache", ".next", ".cache"):
        assert not any(hidden in p for p in paths)
    assert any(ex.reason == "excluded_runtime_dir" for ex in default_res.coverage.exclusions)

    # Custom exclude_dir_names filters build & dist too
    custom_res = AutomaticDiscoveryHandler({"exclude_dir_names": ["build", "dist"]}, None).discover(reader, DiscoveryRequest())
    custom_paths = {a.relative_path for a in custom_res.assets}
    assert "brand/logo.png" in custom_paths
    assert "build/artifact.txt" not in custom_paths
    assert "dist/bundle.txt" not in custom_paths

    # Opt-out exclude_runtime_dirs=False includes runtime directories
    optout_res = AutomaticDiscoveryHandler({"exclude_runtime_dirs": False}, None).discover(reader, DiscoveryRequest())
    optout_paths = {a.relative_path for a in optout_res.assets}
    assert any("__pycache__" in p for p in optout_paths)
    assert any("site-packages" in p for p in optout_paths)


def test_automatic_collapses_vaultcache_and_extracted_unreal_content_packs(tmp_path: Path):
    root = tmp_path / "mixed_design_and_unreal"
    # Standalone Unreal packs outside a delegated Unreal/ library root:
    # 1. Epic VaultCache pack (data/ + binary manifest)
    vault = root / "GamePacks" / "Towns" / "The Bazaar 5.1" / "PersianPackV2"
    (vault / "data" / "Content" / "Textures").mkdir(parents=True)
    (vault / "manifest").write_bytes(b"\x0c\xc0\xbe\x44" + b"\x00" * 32)
    (vault / "data" / "Content" / "Textures" / "T_Rock.uasset").write_bytes(b"\xc1\x83\x2a\x9e" + b"\x00" * 16)

    # 2. Extracted Unreal Content/ pack with valid .uasset binary magic
    content_pack = root / "GamePacks" / "City" / "Havana Street"
    (content_pack / "Content" / "Meshes").mkdir(parents=True)
    (content_pack / "Content" / "Meshes" / "SM_Wall.uasset").write_bytes(b"\xc1\x83\x2a\x9e" + b"\x00" * 16)
    (content_pack / "Content" / "Meshes" / "SM_Door.uasset").write_bytes(b"\xc1\x83\x2a\x9e" + b"\x00" * 16)

    # 3. Extracted Unreal multi-subdir pack (Meshes + Materials with valid .uasset binary magic)
    subdir_pack = root / "GamePacks" / "Animals" / "CompleteAnimals"
    (subdir_pack / "Meshes").mkdir(parents=True)
    (subdir_pack / "Materials").mkdir(parents=True)
    (subdir_pack / "Meshes" / "SK_Bear.uasset").write_bytes(b"\xc1\x83\x2a\x9e" + b"\x00" * 16)
    (subdir_pack / "Materials" / "M_Fur.uasset").write_bytes(b"\xc1\x83\x2a\x9e" + b"\x00" * 16)

    # 4. Ordinary non-Unreal folder named Content/ with plain design files MUST NOT collapse
    non_ue = root / "Branding" / "Campaign"
    (non_ue / "Content").mkdir(parents=True)
    (non_ue / "Content" / "Hero.png").write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 16)
    (non_ue / "Content" / "Brief.pdf").write_bytes(b"%PDF-1.7\nfixture")

    reader = ReadOnlyLibrary("lib-ue-auto", root)
    res = AutomaticDiscoveryHandler({}, None).discover(reader, DiscoveryRequest())
    by_path = {a.relative_path: a for a in res.assets}

    assert "GamePacks/Towns/The Bazaar 5.1/PersianPackV2" in by_path
    assert by_path["GamePacks/Towns/The Bazaar 5.1/PersianPackV2"].package_format == "vaultcache"
    assert "GamePacks/City/Havana Street" in by_path
    assert by_path["GamePacks/City/Havana Street"].handler_id == "unreal"
    assert "GamePacks/Animals/CompleteAnimals" in by_path
    assert by_path["GamePacks/Animals/CompleteAnimals"].handler_id == "unreal"
    # None of the inner .uasset files should appear as loose top-level assets
    assert not any(p.endswith(".uasset") for p in by_path)
    # Non-Unreal Branding/Campaign/Content/* stays loose
    assert "Branding/Campaign/Content/Hero.png" in by_path
    assert "Branding/Campaign/Content/Brief.pdf" in by_path


def test_include_facets_false_and_thumbnail_etag_revocation(app_client, tmp_path: Path):
    client, factory, _ = app_client
    from app.models.asset import AssetPreview
    from app.config import get_settings

    with factory() as db:
        artist = db.scalar(select(User).where(User.username == "artist"))
        lib = Library(name="PerfLib", library_type="automatic", root_path=str(tmp_path / "perf_root"))
        db.add(lib)
        db.flush()
        asset = Asset(
            library_id=lib.id, relative_path="hero.png", title="Hero Card",
            original_name="hero.png", slug="hero-card", package_format="png",
        )
        db.add(asset)
        db.flush()
        sync_physical_item(db, lib, asset, kind="image", handler_id="automatic")
        sync_asset_fts(db, asset.id, is_new=True, asset=asset)
        # Update title and verify O(log N) rowid FTS update works cleanly
        asset.title = "Hero Card Renamed"
        sync_asset_fts(db, asset.id, is_new=False, asset=asset)
        preview = AssetPreview(
            asset_id=asset.id, origin="local", media_type="image",
            cached_filename="etag_test.webp", mime_type="image/webp", is_primary=True,
        )
        db.add(preview)
        db.flush()
        (get_settings().thumbnails_dir / "etag_test.webp").write_bytes(b"RIFF\x00\x00\x00\x00WEBP")
        token, _ = create_api_token(db, artist, name="perf-read", scopes=["read"])
        asset_id, preview_id = asset.id, preview.id
        db.commit()

    headers = {"Authorization": f"Bearer {token}"}
    # 1. include_facets=false omits facets while returning items + FTS reflects renamed title
    res = client.get("/api/assets", params={"q": "Renamed", "include_facets": "false"}, headers=headers)
    assert res.status_code == 200
    body = res.json()
    assert body["total"] == 1
    assert body["items"][0]["id"] == asset_id
    assert body["facets"] == {}

    # 2. Thumbnail returns ETag + 304 on repeat request, then immediately 404 after revocation
    thumb1 = client.get(f"/api/media/thumbnails/{preview_id}", headers=headers)
    assert thumb1.status_code == 200
    etag = thumb1.headers.get("etag")
    assert etag and thumb1.headers.get("cache-control") == "private, no-cache"
    thumb2 = client.get(f"/api/media/thumbnails/{preview_id}", headers={**headers, "If-None-Match": etag})
    assert thumb2.status_code == 304

    with factory() as db:
        db.get(CatalogOccurrence, asset_id).allowed_operations_json = json.dumps(["search"])
        db.commit()
    thumb3 = client.get(f"/api/media/thumbnails/{preview_id}", headers={**headers, "If-None-Match": etag})
    assert thumb3.status_code == 404


def test_bulk_delete_library_cleans_fts_and_preserves_other_libraries(app_client, tmp_path: Path):
    client, factory, _ = app_client
    from sqlalchemy import text

    assert client.post("/api/auth/login", json={"username": "admin", "password": "test-admin-pass-123"}).status_code == 200
    with factory() as db:
        lib_a = Library(name="DeleteMe", library_type="automatic", root_path=str(tmp_path / "del_a"))
        lib_b = Library(name="KeepMe", library_type="automatic", root_path=str(tmp_path / "keep_b"))
        db.add_all([lib_a, lib_b])
        db.flush()
        a1 = Asset(
            library_id=lib_a.id, relative_path="alpha.png", title="UniqueAlphaDelete",
            original_name="alpha.png", slug="alpha", package_format="png",
        )
        b1 = Asset(
            library_id=lib_b.id, relative_path="beta.png", title="UniqueBetaKeep",
            original_name="beta.png", slug="beta", package_format="png",
        )
        db.add_all([a1, b1])
        db.flush()
        db.add(AssetVersion(asset_id=a1.id, label="PNG", package_format="png", relative_path="alpha.png", size_bytes=10))
        db.add(AssetVersion(asset_id=b1.id, label="PNG", package_format="png", relative_path="beta.png", size_bytes=10))
        sync_physical_item(db, lib_a, a1, kind="image", handler_id="automatic", is_new=True)
        sync_physical_item(db, lib_b, b1, kind="image", handler_id="automatic", is_new=True)
        sync_asset_fts(db, a1.id, is_new=True, asset=a1)
        sync_asset_fts(db, b1.id, is_new=True, asset=b1)
        lib_a_id, lib_b_id, b1_id = lib_a.id, lib_b.id, b1.id
        db.commit()

    resp = client.delete(f"/api/libraries/{lib_a_id}")
    assert resp.status_code == 200, resp.text
    assert resp.json()["status"] == "deleted"

    with factory() as db:
        assert db.get(Library, lib_a_id) is None
        assert db.get(Library, lib_b_id) is not None
        assert db.execute(text("SELECT COUNT(*) FROM assets WHERE library_id = :lid"), {"lid": lib_a_id}).scalar() == 0
        assert db.execute(text("SELECT COUNT(*) FROM assets_fts WHERE title = 'UniqueAlphaDelete'")).scalar() == 0
        assert db.execute(text("SELECT COUNT(*) FROM assets_fts WHERE title = 'UniqueBetaKeep'")).scalar() == 1
        assert db.execute(text("PRAGMA foreign_key_check")).fetchall() == []
    assert client.get("/api/assets", params={"q": "UniqueAlphaDelete"}).json()["total"] == 0
    assert client.get("/api/assets", params={"q": "UniqueBetaKeep"}).json()["items"][0]["id"] == b1_id

    # Creating a library with auto_scan=True immediately queues an initial scan job.
    auto_root = tmp_path / "auto_scan_root"
    auto_root.mkdir()
    (auto_root / "note.txt").write_bytes(b"hello")
    created = client.post("/api/libraries", json={
        "name": "AutoScanLib",
        "library_type": "automatic",
        "root_path": str(auto_root),
        "auto_scan": True,
    })
    assert created.status_code == 201, created.text
    assert created.json().get("scan_job_id")
