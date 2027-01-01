"""Rehearse catalog upgrades using a frozen 0.1.0 schema and disposable databases."""

from contextlib import closing
from pathlib import Path
import sqlite3

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine

from app.config import get_settings
from app.services import schema

CURRENT_HEAD = schema.LIBRARY_SETS

_PROTECTED_PROJECTIONS = {
    "asset_tags": "id, asset_id, tag_id, added_by, created_at",
    "collection_assets": "id, collection_id, asset_id, added_by, created_at",
    "favorites": "id, user_id, asset_id, created_at",
    "asset_notes": "id, asset_id, user_id, content, visibility, created_at, updated_at",
    "asset_previews": "id, asset_id, media_type, origin, source_relative_path, remote_url, cached_filename, mime_type, width, height, is_primary, sort_order, created_at",
    "download_history": "id, asset_id, version_id, user_id, filename, bytes_sent, delivery_mode, ip_address, created_at",
}


@pytest.fixture
def catalog(tmp_path, monkeypatch):
    state = tmp_path / "state"
    state.mkdir()
    path = state / "depot.db"
    for key, value in {
        "DEPOT_DATA_DIR": str(state),
        "DEPOT_DATABASE_URL": f"sqlite:///{path.as_posix()}",
        "DEPOT_DEFAULT_UNREAL_PATH": str(tmp_path / "offline-library"),
        "DEPOT_DEFAULT_UNREAL_UNC": "",
    }.items():
        monkeypatch.setenv(key, value)
    get_settings.cache_clear()
    yield path
    get_settings.cache_clear()


def _insert(db, table, **values):
    """Populate frozen required columns with fixture defaults, then specific values."""
    defaults = {}
    for _, column, kind, required, _default, _primary in db.execute(f"PRAGMA table_info({table})"):
        if required:
            defaults[column] = 0 if kind in {"INTEGER", "BIGINT", "BOOLEAN", "FLOAT"} else "fixture"
    defaults.update(values)
    columns = ", ".join(defaults)
    placeholders = ", ".join("?" for _ in defaults)
    db.execute(f"INSERT INTO {table} ({columns}) VALUES ({placeholders})", tuple(defaults.values()))


def _legacy(path: Path, versioned: bool) -> None:
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("PRAGMA journal_mode=WAL")
        db.executescript((schema.MIGRATIONS / "baseline_0001.sql").read_text(encoding="utf-8"))
        _insert(db, "libraries", id="library-1", name="Unreal", library_type="unreal",
                root_path=str(path.parent.parent / "offline-library"))
        _insert(db, "libraries", id="library-2", name="Other", library_type="other",
                root_path=str(path.parent.parent / "other-offline-library"))
        for id_ in ("artist", "producer"):
            _insert(db, "users", id=id_, username=id_, email=f"{id_}@example.invalid")
        _insert(db, "assets", id="asset-1", library_id="library-1", relative_path="Forest",
                title="Artist edited title", package_format="zip", content_fingerprint="original-revision")
        _insert(db, "asset_versions", id="version-1", asset_id="asset-1", relative_path="Forest/Forest.zip")
        _insert(db, "asset_previews", id="preview-1", asset_id="asset-1", source_relative_path="Forest/Cover.png")
        _insert(db, "asset_links", id="link-1", asset_id="asset-1")
        _insert(db, "tags", id="tag-1", slug="woods", name="Woods")
        _insert(db, "asset_tags", id="asset-tag-1", asset_id="asset-1", tag_id="tag-1", added_by="artist")
        _insert(db, "collections", id="collection-1", name="Shots", owner_id="producer")
        _insert(db, "collection_assets", id="collection-item-1", collection_id="collection-1",
                asset_id="asset-1", added_by="producer")
        for id_, visibility in (("artist", "personal"), ("producer", "team")):
            _insert(db, "favorites", id=f"favorite-{id_}", user_id=id_, asset_id="asset-1")
            _insert(db, "asset_notes", id=f"note-{id_}", user_id=id_, asset_id="asset-1",
                    content=f"{visibility} note", visibility=visibility)
        _insert(db, "download_history", id="download-1", asset_id="asset-1", version_id="version-1", user_id="artist")
        _insert(db, "background_jobs", id="job-1", job_type="scan_library", library_id="library-1", status="completed")
        _insert(db, "asset_embeddings", id="embedding-1", asset_id="asset-1", dimensions=2, vector_json="[0.2,0.3]")
        db.execute("INSERT INTO assets_fts (asset_id, title, notes_text) VALUES (?, ?, ?)",
                   ("asset-1", "Artist edited title", "team note"))
        if versioned:
            db.execute("CREATE TABLE alembic_version (version_num VARCHAR(32) NOT NULL PRIMARY KEY)")
            db.execute("INSERT INTO alembic_version VALUES (?)", (schema.BASELINE,))


def _protected_rows(path: Path):
    with closing(sqlite3.connect(path)) as db:
        out = {}
        for table in (
            "libraries", "users", "assets", "asset_versions", "asset_links", "asset_previews", "tags",
            "asset_tags", "collections", "collection_assets", "favorites", "asset_notes",
            "download_history", "background_jobs", "asset_embeddings",
        ):
            cols = _PROTECTED_PROJECTIONS.get(table, "*")
            where = " WHERE asset_id IS NOT NULL" if table in _PROTECTED_PROJECTIONS else ""
            out[table] = db.execute(f"SELECT {cols} FROM {table}{where} ORDER BY id").fetchall()
        return out


def _migrate():
    config = Config()
    config.set_main_option("script_location", str(schema.MIGRATIONS))
    command.upgrade(config, "head")


def test_pre_selector_reader_refuses_selected_only_catalog(monkeypatch):
    """Exercise the startup fence with the schema registry shipped before C2."""
    engine = create_engine("sqlite://")
    selector = '{"scope_version":2,"selection_mode":"selected","include_paths":["Graphics"]}'
    with engine.begin() as connection:
        raw = connection.connection.driver_connection
        for revision, filename in schema._SCHEMA_FILES.items():
            raw.executescript((schema.MIGRATIONS / filename).read_text(encoding="utf-8"))
            if revision == schema.LIBRARY_SCOPE:
                break
        _insert(raw, "libraries", id="selected", library_type="automatic", discovery_config_json=selector)
        connection.exec_driver_sql("CREATE TABLE alembic_version (version_num TEXT PRIMARY KEY)")
        connection.exec_driver_sql("INSERT INTO alembic_version VALUES (?)", (schema.LIBRARY_SCOPE,))
    monkeypatch.delitem(schema._SCHEMA_FILES, schema.LIBRARY_SETS)
    monkeypatch.delitem(schema._SCHEMA_FILES, schema.LIBRARY_SCOPE)
    with pytest.raises(schema.CatalogSchemaError, match="unsupported"), engine.begin() as connection:
        schema.upgrade_sqlite(connection, Path("unused.db"), schema.ASSET_ROUTES,
                              lambda: pytest.fail("Incompatible reader attempted migration"), allow_existing=False)
    with engine.connect() as connection:
        assert connection.exec_driver_sql("SELECT discovery_config_json FROM libraries").scalar_one() == selector
        assert connection.exec_driver_sql("SELECT count(*) FROM background_jobs").scalar_one() == 0


@pytest.mark.parametrize("versioned", [False, True])
def test_legacy_upgrade_is_repeatable_and_recovers_offline_catalog(catalog, versioned):
    _legacy(catalog, versioned)
    before = _protected_rows(catalog)
    engine = create_engine(f"sqlite:///{catalog.as_posix()}")
    with pytest.raises(schema.CatalogSchemaError, match="offline upgrade"):
        schema.ensure_catalog_schema(engine)
    assert _protected_rows(catalog) == before
    for _ in range(2):
        _migrate()
    schema.ensure_catalog_schema(engine)
    engine.dispose()
    assert _protected_rows(catalog) == before
    backups = list((catalog.parent / "backups").glob("*.db"))
    assert len(backups) == 1
    restored = catalog.parent / "restored.db"
    with closing(sqlite3.connect(backups[0])) as saved, closing(sqlite3.connect(restored)) as copy:
        saved.backup(copy)
    assert _protected_rows(restored) == before
    with closing(sqlite3.connect(catalog)) as db:
        assert db.execute("SELECT version_num FROM alembic_version").fetchall() == [(CURRENT_HEAD,)]
        assert db.execute("SELECT id, asset_id, handler_id FROM catalog_items").fetchall() == [
            ("asset-1", "asset-1", "unreal"),
        ]
        assert db.execute("SELECT id, source_revision, license_status FROM catalog_occurrences").fetchall() == [
            ("asset-1", "original-revision", "unknown"),
        ]
        assert db.execute("SELECT asset_id FROM assets_fts WHERE assets_fts MATCH 'edited'").fetchall() == [("asset-1",)]
        assert db.execute("SELECT asset_id FROM assets_fts WHERE assets_fts MATCH 'personal'").fetchall() == []
        assert db.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []


def test_asset_routes_backfill_and_reserve_addresses(catalog):
    _legacy(catalog, versioned=True)
    with closing(sqlite3.connect(catalog)) as db, db:
        _insert(db, "assets", id="asset-2", library_id="library-1", relative_path="ForestExtra", slug="fixture")
    _migrate()

    with closing(sqlite3.connect(catalog)) as db, db:
        db.execute("PRAGMA foreign_keys=ON")
        assert db.execute("SELECT slug, asset_id FROM asset_routes ORDER BY slug").fetchall() == [
            ("fixture", "asset-1"), ("fixture~asset-2", "asset-2"),
        ]
        db.execute("UPDATE assets SET slug = 'renamed' WHERE id = 'asset-1'")
        db.execute("DELETE FROM assets WHERE id = 'asset-2'")
        _insert(db, "assets", id="asset-3", library_id="library-1", relative_path="ForestNew", slug="fixture")
        _insert(db, "assets", id="asset-2", library_id="library-1", relative_path="ForestExtra", slug="elsewhere")
        assert db.execute("SELECT slug, asset_id FROM asset_routes ORDER BY slug").fetchall() == [
            ("fixture", "asset-1"), ("fixture~asset-2", "asset-2"), ("fixture~asset-3", "asset-3"),
        ]


def test_empty_catalog_schema_and_concurrent_service_lock(catalog):
    engine = create_engine(f"sqlite:///{catalog.as_posix()}")
    schema.ensure_catalog_schema(engine)
    schema.ensure_catalog_schema(engine)
    with schema.catalog_lock(catalog):
        with pytest.raises(schema.CatalogSchemaError, match="holds the catalog lock"):
            _migrate()
    assert not (catalog.parent / "backups").exists()
    engine.dispose()


def test_photography_upgrade_keeps_foundation_policy_records(catalog):
    _legacy(catalog, True)
    with closing(sqlite3.connect(catalog)) as db, db:
        db.executescript((schema.MIGRATIONS / "catalog_0002.sql").read_text(encoding="utf-8"))
        _insert(db, "catalog_items", id="asset-1", library_id="library-1", asset_id="asset-1", kind="package",
                format="zip", handler_id="unreal", handler_revision="1")
        _insert(db, "catalog_occurrences", id="asset-1", item_id="asset-1", container_asset_id="asset-1",
                member_key="", source_revision="original-revision", license_status="restricted",
                allowed_operations_json='["search","preview"]', owner="Fixture owner")
        _insert(db, "catalog_library_policies", library_id="library-1", revision="policy-before-photography")
        _insert(db, "catalog_library_grants", library_id="library-1", user_id="artist", operation="search")
        db.execute("UPDATE alembic_version SET version_num = ?", (schema.CATALOG_FOUNDATION,))
    before = _protected_rows(catalog)
    _migrate()
    _migrate()
    assert _protected_rows(catalog) == before
    with closing(sqlite3.connect(catalog)) as db:
        assert db.execute("SELECT version_num FROM alembic_version").fetchone() == (CURRENT_HEAD,)
        assert db.execute("SELECT owner, allowed_operations_json FROM catalog_occurrences").fetchone() == (
            "Fixture owner", '["search","preview"]',
        )
        assert db.execute("SELECT library_id, user_id, operation FROM catalog_library_grants").fetchall() == [
            ("library-1", "artist", "search"),
        ]
        assert db.execute("SELECT * FROM photo_groups").fetchall() == []


def test_folder_delivery_upgrade_keeps_existing_photo_groups(catalog):
    _legacy(catalog, True)
    with closing(sqlite3.connect(catalog)) as db, db:
        for filename in ("catalog_0002.sql", "photography_0003.sql"):
            db.executescript((schema.MIGRATIONS / filename).read_text(encoding="utf-8"))
        _insert(db, "catalog_items", id="photo-group", library_id="library-1", kind="photograph",
                format="photo_group", handler_id="photography", handler_revision="1")
        _insert(db, "photo_groups", id="photo-group", library_id="library-1", capture_key="capture", folder="Photos")
        db.execute("UPDATE alembic_version SET version_num = ?", (schema.PHOTOGRAPHY,))
    before = _protected_rows(catalog)
    _migrate()
    _migrate()
    assert _protected_rows(catalog) == before
    with closing(sqlite3.connect(catalog)) as db:
        assert db.execute("SELECT id, capture_key FROM photo_groups").fetchall() == [("photo-group", "capture")]
        assert db.execute("SELECT * FROM folder_delivery_manifests").fetchall() == []


def test_local_ai_upgrade_preserves_zip_exports_and_legacy_embeddings(catalog):
    _legacy(catalog, True)
    with closing(sqlite3.connect(catalog)) as db, db:
        for filename in ("catalog_0002.sql", "photography_0003.sql", "delivery_0004.sql", "zip_exports_0005.sql"):
            db.executescript((schema.MIGRATIONS / filename).read_text(encoding="utf-8"))
        _insert(
            db, "zip_export_requests", job_id="job-1", request_key="req-key-1",
            asset_id="asset-1", token_id="tok-1", source_revision="rev-1", selected_ids_json='["m1"]',
        )
        db.execute("UPDATE alembic_version SET version_num = ?", (schema.ZIP_EXPORT,))
    before = _protected_rows(catalog)
    _migrate()
    _migrate()
    assert _protected_rows(catalog) == before
    with closing(sqlite3.connect(catalog)) as db:
        assert db.execute("SELECT version_num FROM alembic_version").fetchone() == (CURRENT_HEAD,)
        assert db.execute("SELECT id, vector_json FROM asset_embeddings").fetchall() == [("embedding-1", "[0.2,0.3]")]
        assert db.execute("SELECT job_id, request_key FROM zip_export_requests").fetchall() == [("job-1", "req-key-1")]
        assert db.execute("SELECT * FROM inference_hosts").fetchall() == []
        assert db.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []


def test_universal_ui_upgrade_preserves_local_ai_state(catalog):
    _legacy(catalog, True)
    with closing(sqlite3.connect(catalog)) as db, db:
        for filename in (
            "catalog_0002.sql", "photography_0003.sql", "delivery_0004.sql",
            "zip_exports_0005.sql", "local_ai_0006.sql",
        ):
            db.executescript((schema.MIGRATIONS / filename).read_text(encoding="utf-8"))
        _insert(
            db, "inference_hosts", id="host-1", name="LAN Host", provider="ollama",
            endpoint_url="http://127.0.0.1:11434", schedule_mode="immediate",
            created_at="2026-01-01T00:00:00+00:00", updated_at="2026-01-01T00:00:00+00:00",
        )
        db.execute("UPDATE alembic_version SET version_num = ?", (schema.LOCAL_AI,))
    before = _protected_rows(catalog)
    _migrate()
    _migrate()
    assert _protected_rows(catalog) == before
    with closing(sqlite3.connect(catalog)) as db:
        assert db.execute("SELECT version_num FROM alembic_version").fetchone() == (CURRENT_HEAD,)
        assert db.execute("SELECT id, name FROM inference_hosts").fetchall() == [("host-1", "LAN Host")]
        assert db.execute("SELECT * FROM smart_collections").fetchall() == []
        assert db.execute("SELECT * FROM bulk_change_batches").fetchall() == []
        assert db.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []


def test_catalog_performance_upgrade_preserves_universal_ui_state(catalog):
    _legacy(catalog, True)
    with closing(sqlite3.connect(catalog)) as db, db:
        for filename in (
            "catalog_0002.sql", "photography_0003.sql", "delivery_0004.sql",
            "zip_exports_0005.sql", "local_ai_0006.sql", "universal_ui_0007.sql",
        ):
            db.executescript((schema.MIGRATIONS / filename).read_text(encoding="utf-8"))
        _insert(
            db, "smart_collections", id="sc-1", name="Videos", slug="videos",
            created_at="2026-01-01T00:00:00+00:00", updated_at="2026-01-01T00:00:00+00:00",
        )
        _insert(
            db, "bulk_change_batches", id="bb-1", action="add_tags",
            created_at="2026-01-01T00:00:00+00:00",
        )
        db.execute("UPDATE alembic_version SET version_num = ?", (schema.UNIVERSAL_UI,))
    before = _protected_rows(catalog)
    _migrate()
    _migrate()
    assert _protected_rows(catalog) == before
    with closing(sqlite3.connect(catalog)) as db:
        assert db.execute("SELECT version_num FROM alembic_version").fetchone() == (CURRENT_HEAD,)
        assert db.execute("SELECT id, name FROM smart_collections").fetchall() == [("sc-1", "Videos")]
        assert db.execute("SELECT id, action FROM bulk_change_batches").fetchall() == [("bb-1", "add_tags")]
        idx_names = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='index'")}
        assert {
            "ix_assets_lib_rel_lower",
            "ix_asset_versions_asset_rel_lower",
            "ix_asset_versions_rel_lower",
            "ix_catalog_occ_root_rights",
            "ix_catalog_items_asset_kind",
            "ix_assets_lib_indexed_at",
        } <= idx_names
        assert db.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []


def test_item_curation_upgrade_from_0008_preserves_mismatched_ids_and_photo_curation(catalog):
    """Upgrading from 0008->0010 maps mismatched CatalogItem.id!=Asset.id and imports photo_* curation."""
    _legacy(catalog, True)
    with closing(sqlite3.connect(catalog)) as db, db:
        for filename in (
            "catalog_0002.sql", "photography_0003.sql", "delivery_0004.sql",
            "zip_exports_0005.sql", "local_ai_0006.sql", "universal_ui_0007.sql",
            "catalog_perf_0008.sql",
        ):
            db.executescript((schema.MIGRATIONS / filename).read_text(encoding="utf-8"))
        # Mismatched CatalogItem.id vs Asset.id
        _insert(
            db, "catalog_items", id="item-mismatched-1", library_id="library-1", asset_id="asset-1",
            kind="package", format="zip", handler_id="unreal", handler_revision="1",
        )
        _insert(
            db, "catalog_occurrences", id="occ-mismatched-1", item_id="item-mismatched-1",
            container_asset_id="asset-1", member_key="", source_revision="original-revision",
            license_status="known", allowed_operations_json='["search","preview","download"]',
        )
        # Photo group with photo-only curation tables populated
        _insert(
            db, "catalog_items", id="pg-1", library_id="library-1",
            kind="photograph", format="photo_group", handler_id="photography", handler_revision="1",
        )
        _insert(db, "photo_groups", id="pg-1", library_id="library-1", capture_key="cap-1", folder="Photos")
        _insert(db, "photo_favorites", group_id="pg-1", user_id="artist")
        _insert(db, "photo_tags", group_id="pg-1", tag_id="tag-1")
        _insert(db, "photo_collections", collection_id="collection-1", group_id="pg-1")
        db.execute("UPDATE alembic_version SET version_num = ?", (schema.CATALOG_PERFORMANCE,))

    before = _protected_rows(catalog)
    _migrate()
    _migrate()
    assert _protected_rows(catalog) == before

    with closing(sqlite3.connect(catalog)) as db:
        assert db.execute("SELECT version_num FROM alembic_version").fetchone() == (CURRENT_HEAD,)
        assert db.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []
        # Mismatched item_id resolved through catalog_legacy_mappings onto every physical curation row
        assert db.execute(
            "SELECT item_id FROM catalog_legacy_mappings WHERE legacy_kind='asset' AND legacy_id='asset-1'"
        ).fetchone() == ("item-mismatched-1",)
        assert db.execute("SELECT item_id FROM asset_tags WHERE id='asset-tag-1'").fetchone() == ("item-mismatched-1",)
        assert db.execute("SELECT item_id FROM favorites WHERE id='favorite-artist'").fetchone() == ("item-mismatched-1",)
        assert db.execute("SELECT item_id FROM collection_assets WHERE id='collection-item-1'").fetchone() == ("item-mismatched-1",)
        assert db.execute("SELECT item_id FROM asset_notes WHERE id='note-artist'").fetchone() == ("item-mismatched-1",)
        # Photo group curation imported deterministically with asset_id NULL
        assert db.execute(
            "SELECT item_id, asset_id, provenance FROM favorites WHERE item_id='pg-1' AND user_id='artist'"
        ).fetchone() == ("pg-1", None, "migrated_photo_group")
        assert db.execute(
            "SELECT item_id, asset_id, provenance FROM asset_tags WHERE item_id='pg-1' AND tag_id='tag-1'"
        ).fetchone() == ("pg-1", None, "migrated_photo_group")
        assert db.execute(
            "SELECT item_id, asset_id, provenance FROM collection_assets WHERE item_id='pg-1' AND collection_id='collection-1'"
        ).fetchone() == ("pg-1", None, "migrated_photo_group")
        # Legacy photo_group mapped in catalog_groups + catalog_legacy_mappings
        assert db.execute("SELECT group_kind FROM catalog_groups WHERE item_id='pg-1'").fetchone() == ("photo_group",)
        assert db.execute(
            "SELECT item_id FROM catalog_legacy_mappings WHERE legacy_kind='photo_group' AND legacy_id='pg-1'"
        ).fetchone() == ("pg-1",)


@pytest.mark.parametrize("problem", ["drift", "newer", "partial"])
def test_unknown_schema_is_rejected(catalog, problem):
    if problem != "partial":
        _legacy(catalog, True)
    with closing(sqlite3.connect(catalog)) as db, db:
        if problem == "partial":
            db.execute("CREATE TABLE assets (id TEXT)")
        elif problem == "newer":
            db.execute("UPDATE alembic_version SET version_num = 'future'")
        else:
            db.execute("ALTER TABLE assets ADD COLUMN unknown TEXT")
    with pytest.raises(schema.CatalogSchemaError):
        _migrate()
    assert not (catalog.parent / "backups").exists()


@pytest.mark.parametrize("phase", ["ddl", "backfill"])
def test_interrupted_upgrade_rolls_back_before_successful_retry(catalog, monkeypatch, phase):
    _legacy(catalog, False)
    before = _protected_rows(catalog)
    real_verify = schema._validate_schema

    def fail_after_migration(connection, revision):
        real_verify(connection, revision)
        if phase == "backfill" and revision == CURRENT_HEAD:
            raise InterruptedError("before committing the backfill")

    from sqlalchemy import event
    from sqlalchemy.engine import Engine

    def fail_during_ddl(_connection, _cursor, statement, *_args):
        if phase == "ddl" and statement.lstrip().startswith("CREATE TABLE catalog_occurrences"):
            raise InterruptedError("during the additive DDL")

    with monkeypatch.context() as injected:
        injected.setattr(schema, "_validate_schema", fail_after_migration)
        event.listen(Engine, "before_cursor_execute", fail_during_ddl)
        try:
            with pytest.raises(InterruptedError):
                _migrate()
        finally:
            event.remove(Engine, "before_cursor_execute", fail_during_ddl)
    assert _protected_rows(catalog) == before
    with closing(sqlite3.connect(catalog)) as db:
        assert db.execute("SELECT name FROM sqlite_master WHERE name LIKE 'catalog_%' OR name='alembic_version'").fetchall() == []
    _migrate()
    assert _protected_rows(catalog) == before
