"""Validate the SQLite catalog before startup or a reviewed forward upgrade."""

from __future__ import annotations

import hashlib
import os
import shutil
import sqlite3
import tempfile
from collections.abc import Iterator
from contextlib import closing, contextmanager
from pathlib import Path

from alembic import command
from alembic.config import Config
from sqlalchemy.engine import Connection, Engine

from app.config import PROJECT_ROOT, get_settings
from app.core.file_lock import FileLockBusy, exclusive_file_lock
from app.core.path_guard import detect_windows_unc

BASELINE = "0001_initial_schema"
CATALOG_FOUNDATION = "0002_catalog_foundation"
PHOTOGRAPHY = "0003_photo_groups"
FOLDER_DELIVERY = "0004_folder_delivery"
ZIP_EXPORT = "0005_zip_exports"
LOCAL_AI = "0006_local_ai"
UNIVERSAL_UI = "0007_universal_ui"
CATALOG_PERFORMANCE = "0008_catalog_performance"
ITEM_IDENTITY = "0009_item_identity"
ITEM_CURATION = "0010_item_curation"
DELIVERY_SNAPSHOTS = "0011_delivery_snapshots"
ITEM_SEARCH = "0012_item_search"
INFERENCE_POLICY = "0013_inference_policy"
ASSET_ROUTES = "0014_asset_routes"
LIBRARY_SCOPE = "0015_library_scope"
LIBRARY_SETS = "0016_library_sets"
MIGRATIONS = PROJECT_ROOT / "backend" / "alembic"
_SCHEMA_FILES = {
    BASELINE: "baseline_0001.sql",
    CATALOG_FOUNDATION: "catalog_0002.sql",
    PHOTOGRAPHY: "photography_0003.sql",
    FOLDER_DELIVERY: "delivery_0004.sql",
    ZIP_EXPORT: "zip_exports_0005.sql",
    LOCAL_AI: "local_ai_0006.sql",
    UNIVERSAL_UI: "universal_ui_0007.sql",
    CATALOG_PERFORMANCE: "catalog_perf_0008.sql",
    ITEM_IDENTITY: "item_identity_0009.sql",
    ITEM_CURATION: "item_curation_0010.sql",
    DELIVERY_SNAPSHOTS: "delivery_snapshots_0011.sql",
    ITEM_SEARCH: "item_search_0012.sql",
    INFERENCE_POLICY: "inference_policy_0013.sql",
    ASSET_ROUTES: "asset_routes_0014.sql",
    LIBRARY_SCOPE: "scope_0015.sql",
    LIBRARY_SETS: "library_sets_0016.sql",
}


class CatalogSchemaError(RuntimeError):
    """The catalog cannot be opened without risking an unsafe schema change."""


class CatalogLockHeld(CatalogSchemaError):
    """An active Depot process owns a requested catalog fence."""


def _path_overlaps(left: str, right: str) -> bool:
    left, right = (os.path.normcase(os.path.abspath(value)) for value in (left, right))
    try:
        return os.path.commonpath((left, right)) in (left, right)
    except ValueError:
        return False


def check_storage_separation(root: str, database_path: Path, data_path: Path) -> None:
    """Check lexical paths and known mapped-drive aliases without reading a library."""
    if not root.strip():
        return
    root_aliases = {root, detect_windows_unc(root) or root}
    for output in (
        database_path, data_path, data_path / "thumbnails", data_path / "archive_cache", data_path / "logs",
    ):
        value = os.fspath(output)
        aliases = {value, os.fspath(output.resolve()), detect_windows_unc(value) or value}
        if any(_path_overlaps(source, destination) for source in root_aliases for destination in aliases):
            raise CatalogSchemaError("Catalog or generated storage overlaps a source library.")


def catalog_path(engine: Engine) -> Path:
    database = engine.url.database
    if engine.dialect.name != "sqlite" or not database or database == ":memory:" or engine.url.query:
        raise CatalogSchemaError("Depot schema maintenance requires a local SQLite file.")
    path = Path(database).absolute()
    if os.fspath(path).startswith(("\\\\", "//")) or detect_windows_unc(os.fspath(path)):
        raise CatalogSchemaError("The SQLite catalog must be on local storage.")
    settings = get_settings()
    for root in (settings.default_unreal_path, settings.default_unreal_unc):
        check_storage_separation(root, path, settings.data_path)
    return path.resolve()


@contextmanager
def _file_lock(lock_path: Path, description: str, *, wait_seconds: float = 0) -> Iterator[None]:
    try:
        with exclusive_file_lock(lock_path, wait_seconds=wait_seconds):
            yield
    except FileLockBusy as exc:
        raise CatalogLockHeld(f"Another Depot process holds the {description} lock.") from exc


def scanner_lock(path: Path, *, wait_seconds: float = 0):
    """Fence the child process independently of the supervising server's lifetime."""
    return _file_lock(path.with_name(path.name + ".depot-scanner-lock"), "scanner", wait_seconds=wait_seconds)


def library_scan_lock(path: Path, library_id: str):
    """Serialize one library's scans with root and discovery-policy changes."""
    key = hashlib.sha256(library_id.encode("utf-8")).hexdigest()[:32]
    return _file_lock(path.with_name(f"{path.name}.depot-library-{key}.lock"), "library scan")


@contextmanager
def catalog_lock(path: Path) -> Iterator[None]:
    """Exclude another Depot server or maintenance process, including an orphan scanner."""
    with _file_lock(path.with_name(path.name + ".depot-lock"), "catalog"):
        # A child can accept work only after acquiring this lock and acknowledging its parent.
        with scanner_lock(path, wait_seconds=8):
            pass
        yield


def _schema(execute) -> dict[tuple[str, str], str]:
    return {
        (kind, name): " ".join(sql.split())
        for kind, name, sql in execute(
            "SELECT type, name, sql FROM sqlite_master "
            "WHERE sql IS NOT NULL AND name NOT LIKE 'sqlite_%' "
            "AND name NOT IN ('assets_fts_data','assets_fts_idx','assets_fts_content',"
            "'assets_fts_docsize','assets_fts_config','items_fts_data','items_fts_idx',"
            "'items_fts_content','items_fts_docsize','items_fts_config','alembic_version')"
        )
    }


def _expected_schema(revision: str) -> dict[tuple[str, str], str]:
    if revision not in _SCHEMA_FILES:
        raise CatalogSchemaError("No frozen schema definition for the requested revision.")
    with closing(sqlite3.connect(":memory:")) as reference:
        for version, filename in _SCHEMA_FILES.items():
            reference.executescript((MIGRATIONS / filename).read_text(encoding="utf-8"))
            if version == revision:
                break
        return _schema(reference.execute)


def _validate_schema(connection: Connection, revision: str) -> None:
    expected = _expected_schema(revision)
    actual = _schema(connection.exec_driver_sql)
    if actual != expected:
        changed = sum(expected.get(key) != actual.get(key) for key in expected.keys() | actual.keys())
        raise CatalogSchemaError(f"Catalog schema differs from the reviewed {revision} schema ({changed} objects).")


def _verify_integrity(connection: Connection) -> None:
    if (connection.exec_driver_sql("PRAGMA integrity_check").scalars().all() != ["ok"]
            or connection.exec_driver_sql("PRAGMA foreign_key_check").first() is not None):
        raise CatalogSchemaError("Catalog integrity verification failed.")


def _backup(path: Path) -> None:
    backup_dir = path.parent / "backups"
    if backup_dir.resolve() != backup_dir:
        raise CatalogSchemaError("The catalog backup directory cannot be redirected.")
    wal = path.with_name(path.name + "-wal")
    disk_bytes = path.stat().st_size + (wal.stat().st_size if wal.exists() else 0)
    if shutil.disk_usage(path.parent).free < 2 * (disk_bytes + 1024 * 1024):
        raise CatalogSchemaError("Insufficient space for a catalog backup and migration.")
    backup_dir.mkdir(exist_ok=True)
    descriptor, filename = tempfile.mkstemp(prefix="catalog-", suffix=".db", dir=backup_dir)
    os.close(descriptor)
    backup_path = Path(filename)
    try:
        with (
            closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as source,
            closing(sqlite3.connect(backup_path)) as destination,
        ):
            source.backup(destination)
            if (destination.execute("PRAGMA integrity_check").fetchall() != [("ok",)]
                    or destination.execute("PRAGMA foreign_key_check").fetchone() is not None):
                raise CatalogSchemaError("The catalog backup failed integrity verification.")
    except Exception:
        backup_path.unlink(missing_ok=True)
        raise


def upgrade_sqlite(connection: Connection, path: Path, head: str, run, *, allow_existing: bool) -> None:
    """Run schema changes and version changes in one SQLite write transaction."""
    connection.exec_driver_sql("PRAGMA foreign_keys=ON")
    connection.exec_driver_sql("BEGIN IMMEDIATE")
    has_version = connection.exec_driver_sql(
        "SELECT 1 FROM sqlite_master WHERE name='alembic_version' AND type='table'"
    ).first() is not None
    revisions = connection.exec_driver_sql("SELECT version_num FROM alembic_version").scalars().all() if has_version else []
    populated = bool(_schema(connection.exec_driver_sql))
    if has_version and (len(revisions) != 1 or revisions[0] not in _SCHEMA_FILES):
        raise CatalogSchemaError("Catalog revision is empty, ambiguous or unsupported.")
    if populated or has_version:
        current = revisions[0] if revisions else BASELINE
        _validate_schema(connection, current)
        for root, unc in connection.exec_driver_sql("SELECT root_path, unc_path FROM libraries"):
            for source in (root, unc):
                if source:
                    check_storage_separation(source, path, get_settings().data_path)
        if revisions == [head]:
            return
        if not allow_existing:
            raise CatalogSchemaError("Catalog needs an offline upgrade. Run alembic upgrade head before startup.")
        _verify_integrity(connection)
        _backup(path)
        if not has_version:
            connection.exec_driver_sql(
                "CREATE TABLE alembic_version (version_num VARCHAR(32) NOT NULL, "
                "CONSTRAINT alembic_version_pkc PRIMARY KEY (version_num))"
            )
            connection.exec_driver_sql("INSERT INTO alembic_version (version_num) VALUES (?)", (BASELINE,))
    run()
    _validate_schema(connection, head)
    _verify_integrity(connection)


def ensure_catalog_schema(engine: Engine, *, locked: bool = False) -> None:
    config = Config()
    config.set_main_option("script_location", str(MIGRATIONS).replace("%", "%%"))
    config.attributes.update(engine=engine, startup=True, locked=locked)
    command.upgrade(config, "head")
