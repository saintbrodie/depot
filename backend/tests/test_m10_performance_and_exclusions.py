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
from app.services.catalog_access import Operation, asset_access, visible_asset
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
