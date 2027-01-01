"""M9 release-evidence acceptance tests (M9.1, M9.2, M9.5)."""

from __future__ import annotations

import json
import sqlite3
import sys
from contextlib import closing
from pathlib import Path

from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select

from app.config import PROJECT_ROOT, get_settings
from app.core.security import create_api_token, hash_password
from app.database import get_engine, get_session_factory, reset_engine_for_tests
from app.main import create_app
from app.models.job import BackgroundJob
from app.models.library import Library
from app.models.universal import SmartCollection
from app.models.user import User
from app.services import schema
from app.services.catalog_access import Operation
from app.services.indexer import scan_library
from app.services.seed import ensure_schema, seed_defaults

SCRIPTS_DIR = PROJECT_ROOT / "backend" / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from benchmark_m9 import run_m9_benchmark  # noqa: E402
from restore_catalog import restore  # noqa: E402


def _insert_row(db, table: str, **values) -> None:
    defaults = {}
    for _, column, kind, required, _default, _primary in db.execute(f"PRAGMA table_info({table})"):
        if required:
            if kind in {"INTEGER", "BIGINT", "BOOLEAN", "FLOAT"}:
                defaults[column] = 0
            elif "DATETIME" in kind.upper() or column.endswith("_at"):
                defaults[column] = "2026-01-01 00:00:00"
            elif column in {"ue_versions_json", "manual_override_fields_json", "scopes_json"}:
                defaults[column] = "[]"
            elif column.endswith("_json"):
                defaults[column] = "{}"
            else:
                defaults[column] = "fixture"
    defaults.update(values)
    cols = ", ".join(defaults)
    qs = ", ".join("?" for _ in defaults)
    db.execute(f"INSERT INTO {table} ({cols}) VALUES ({qs})", tuple(defaults.values()))


def test_m91_clean_upgrade_backup_restore_restart_offline_and_cancel(tmp_path: Path, monkeypatch):
    state = tmp_path / "state"
    root = tmp_path / "source_lib"
    offline_moved = tmp_path / "source_lib_offline"
    state.mkdir()
    root.mkdir()
    sample = root / "prop_model.txt"
    sample_bytes = b"original read-only source bytes for M9.1"
    sample.write_bytes(sample_bytes)
    orig_mtime = sample.stat().st_mtime

    db_path = state / "depot.db"
    db_url = f"sqlite:///{db_path.as_posix()}"
    for k, v in {
        "DEPOT_DATA_DIR": str(state),
        "DEPOT_DATABASE_URL": db_url,
        "DEPOT_DEFAULT_UNREAL_PATH": str(root),
        "DEPOT_DEFAULT_UNREAL_UNC": "",
        "DEPOT_HOST": "127.0.0.1",
        "DEPOT_EXPOSE_LAN": "false",
        "DEPOT_ENRICH_ENABLED": "false",
        "DEPOT_SEMANTIC_PROVIDER": "none",
        "DEPOT_ADMIN_PASSWORD": "m91-admin-pass-123",
    }.items():
        monkeypatch.setenv(k, v)
    get_settings.cache_clear()

    # 1. Seed frozen legacy 0001_initial_schema catalog
    with closing(sqlite3.connect(db_path)) as db, db:
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("PRAGMA journal_mode=WAL")
        db.executescript((schema.MIGRATIONS / "baseline_0001.sql").read_text(encoding="utf-8"))
        _insert_row(db, "libraries", id="lib-legacy", name="Legacy Root", library_type="unreal", root_path=str(root))
        _insert_row(db, "users", id="u-admin", username="legacy_admin", email="legacy@example.invalid",
                    password_hash=hash_password("m91-admin-pass-123"), role="admin", is_active=1)
        _insert_row(db, "assets", id="a-legacy", library_id="lib-legacy", relative_path="prop_model.txt",
                    title="Legacy Prop", original_name="prop_model.txt", slug="legacy-prop",
                    package_format="txt", content_fingerprint="rev-1")
        db.execute("INSERT INTO assets_fts (asset_id, title) VALUES ('a-legacy', 'Legacy Prop')")
        db.execute("CREATE TABLE alembic_version (version_num VARCHAR(32) NOT NULL PRIMARY KEY)")
        db.execute("INSERT INTO alembic_version VALUES (?)", (schema.BASELINE,))

    # 2. Forward upgrade twice + backup restore integrity verification
    cfg = Config()
    cfg.set_main_option("script_location", str(schema.MIGRATIONS))
    command.upgrade(cfg, "head")
    command.upgrade(cfg, "head")

    backups = list((state / "backups").glob("*.db"))
    assert len(backups) == 1
    restored = state / "restored.db"
    with closing(sqlite3.connect(backups[0])) as src, closing(sqlite3.connect(restored)) as dst:
        src.backup(dst)
    with closing(sqlite3.connect(restored)) as rdb:
        assert rdb.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
        assert rdb.execute("PRAGMA foreign_key_check").fetchall() == []
        assert rdb.execute("SELECT id, title FROM assets").fetchall() == [("a-legacy", "Legacy Prop")]
    with closing(sqlite3.connect(db_path)) as cdb:
        assert cdb.execute("SELECT version_num FROM alembic_version").fetchone() == (schema.LIBRARY_SETS,)
        assert cdb.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
        assert cdb.execute("PRAGMA foreign_key_check").fetchall() == []

    # 3. Boot service, create smart collection & token, verify offline resilience & recovery
    reset_engine_for_tests(db_url)
    ensure_schema(get_engine())
    factory = get_session_factory()
    with factory() as db:
        seed_defaults(db)
        admin = db.scalar(select(User).where(User.username == "legacy_admin"))
        raw_tok, _ = create_api_token(db, admin, name="m91-tok", scopes=["search", "admin"])

    with TestClient(create_app()) as client:
        hdrs = {"Authorization": f"Bearer {raw_tok}"}
        assert client.get("/api/assets", headers=hdrs).json()["total"] == 1
        assert client.post("/api/auth/login", json={"username": "legacy_admin", "password": "m91-admin-pass-123"}).status_code == 200
        sc = client.post("/api/smart-collections", json={
            "name": "M91 Saved",
            "scope": "team",
            "definition": {"query_version": "1", "q": "Legacy"},
        })
        assert sc.status_code == 201
        sc_id = sc.json()["id"]

        # Simulate offline root: records MUST NOT be deleted
        root.rename(offline_moved)
        with factory() as db:
            res = scan_library(db, "lib-legacy")
            lib = db.get(Library, "lib-legacy")
            assert lib.health_status == "offline"
            assert res.get("status") == "offline" or res.get("error") is not None
        assert client.get("/api/assets", headers=hdrs).json()["total"] == 1

        # Reconnect root -> recovers online
        offline_moved.rename(root)
        test_conn = client.post("/api/libraries/lib-legacy/test", headers=hdrs)
        assert test_conn.status_code == 200
        assert test_conn.json()["status"] == "online"

        # Queue and cancel a background job cleanly
        with factory() as db:
            j = BackgroundJob(job_type="scan_library", library_id="lib-legacy", status="queued")
            db.add(j)
            db.commit()
            cancel_id = j.id
        cancelled = client.post(f"/api/admin/jobs/{cancel_id}/cancel", headers=hdrs)
        assert cancelled.status_code == 200 and cancelled.json()["status"] == "cancelled"

    # 4. Restart service and verify persisted smart collection, token, FTS5, and source integrity
    reset_engine_for_tests(db_url)
    with TestClient(create_app()) as client2:
        hdrs = {"Authorization": f"Bearer {raw_tok}"}
        found = client2.get("/api/assets", headers=hdrs, params={"q": "Legacy"})
        assert found.status_code == 200 and found.json()["total"] == 1
        sc_res = client2.get(f"/api/smart-collections/{sc_id}", headers=hdrs)
        assert sc_res.status_code == 200 and sc_res.json()["total"] == 1

    assert sample.read_bytes() == sample_bytes
    assert sample.stat().st_mtime == orig_mtime
    get_settings.cache_clear()


def test_creative_catalog_restore_preserves_routes_grants_sources_and_both_indexes(app_client, tmp_path):
    from app.models import Asset
    from app.models.catalog import AssetRoute, CatalogGroup, CatalogLibraryGrant, CatalogLibraryPolicy
    from test_automatic_catalog import _create, _login, _snapshot
    from test_creative_groups import _group_fixture

    client, factory, _ = app_client
    root = tmp_path / "Source-fixtures"
    _group_fixture(root)
    original = _snapshot(root)
    _login(client)
    library_id = _create(client, root)
    with factory() as db:
        assert scan_library(db, library_id)["status"] == "completed"
        asset_id = db.scalar(select(Asset.id).where(Asset.library_id == library_id, Asset.package_format == "svg"))
        group_id = db.scalar(select(CatalogGroup.item_id).where(CatalogGroup.library_id == library_id,
                                                               CatalogGroup.group_kind == "variant"))
        route = db.scalar(select(AssetRoute.slug).where(AssetRoute.asset_id == asset_id))
        artist_id = db.scalar(select(User.id).where(User.username == "artist"))
        admin_id = db.scalar(select(User.id).where(User.username == "admin"))
    assert route and group_id
    for item_id, description in [(asset_id, "PolishedPhysicalFixture"), (group_id, "PolishedVirtualFixture")]:
        result = client.patch(f"/api/items/{item_id}/metadata", json={"description": description})
        assert result.is_success, result.text
    manual_url = "https://example.com/synthetic-restore-fixture"
    manual = client.post(f"/api/items/{group_id}/web-sources", json={"url": manual_url})
    assert manual.status_code == 201, manual.text
    with factory() as db:
        db.add(CatalogLibraryPolicy(library_id=library_id, revision="synthetic-restore"))
        db.add(CatalogLibraryGrant(library_id=library_id, user_id=artist_id, operation="search"))
        for op in ("search", "preview", "download"):
            db.add(CatalogLibraryGrant(library_id=library_id, user_id=admin_id, operation=op))
        db.commit()
    db_file = Path(get_engine().url.database).resolve()
    backup = tmp_path / "current-backup.sqlite"
    restored_state = tmp_path / "restored-state"
    restored_state.mkdir()
    recovered = restored_state / "rollback.sqlite"
    with closing(sqlite3.connect(db_file.as_uri() + "?mode=ro", uri=True)) as source, closing(sqlite3.connect(backup)) as target:
        source.backup(target)
    result = client.patch(f"/api/items/{group_id}/metadata", json={"description": "EditedAfterBackup"})
    assert result.is_success, result.text
    restore(backup, recovered)
    with closing(sqlite3.connect(recovered.as_uri() + "?mode=ro", uri=True)) as db:
        assert db.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []
        assert db.execute("SELECT version_num FROM alembic_version").fetchone() == (schema.LIBRARY_SETS,)
        assert db.execute("SELECT asset_id FROM asset_routes WHERE slug=?", (route,)).fetchone() == (asset_id,)
        assert db.execute("SELECT canonical_url FROM catalog_product_sources WHERE source_id=?",
                          (manual.json()["source_id"],)).fetchone() == (manual_url,)
        assert db.execute("SELECT operation FROM catalog_library_grants WHERE library_id=? AND user_id=?",
                          (library_id, artist_id)).fetchall() == [("search",)]
        assert db.execute("SELECT asset_id FROM assets_fts WHERE assets_fts MATCH 'PolishedPhysicalFixture'").fetchall() == [(asset_id,)]
        assert db.execute("SELECT item_id FROM items_fts WHERE items_fts MATCH 'PolishedVirtualFixture'").fetchall() == [(group_id,)]
        assert db.execute("SELECT item_id FROM items_fts WHERE items_fts MATCH 'EditedAfterBackup'").fetchall() == []
    assert _snapshot(root) == original


def test_m92_synthetic_workload_and_configured_ceilings():
    report = run_m9_benchmark(workload_files=60)
    m92 = report["m92_workload"]
    assert m92["error_rate"] == 0.0
    assert m92["item_count"] >= 50
    assert m92["cold_scan_ms"] >= 0.0
    assert m92["incremental_scan_ms"] >= 0.0
    assert m92["search_p95_ms"] < 2000.0
    assert m92["peak_tracemalloc_mib"] > 0.0
    ceilings = m92["configured_ceilings"]
    assert ceilings["derivative_max_concurrency"] >= 1
    assert ceilings["inference_max_active_jobs"] >= 1
    assert ceilings["derivative_cache_max_mib"] >= 1


def test_m95_retrieval_and_context_efficiency_contracts():
    report = run_m9_benchmark(workload_files=20)
    m95 = report["m95_retrieval"]
    assert m95["provider_mode"] == "deterministic_provider_double"
    assert m95["token_count_method"] == "estimated_chars_div_4"
    assert m95["unauthorized_leaks"] == 0
    assert m95["local_model_jobs_cold"] > 0
    assert m95["local_model_jobs_completed_cold"] == m95["local_model_jobs_cold"] == m95["open_assets"]
    assert m95["local_model_jobs_warm_rescan"] == 0
    assert m95["cache_reuse_rate"] == 1.0

    strats = m95["strategies"]
    ctx = strats["compact_agent_context"]
    detail = strats["detail_by_detail"]
    full = strats["full_catalog_dump"]
    kw = strats["keyword_baseline"]
    hyb = strats["hybrid_local_double"]

    assert ctx["avg_depot_calls"] == 1.0
    assert detail["avg_depot_calls"] > 1.0
    assert ctx["avg_visible_bytes"] < detail["avg_visible_bytes"] < full["avg_visible_bytes"]
    assert hyb["recall_at_5"] >= kw["recall_at_5"]
    assert ctx["hit_at_5"] >= kw["hit_at_5"]
